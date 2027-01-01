import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier, Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, close_old_connections, connection
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from organizations.login_identity import normalize_login_email
from organizations.login_rate_limit import LoginRateLimitExceeded
from organizations.models import (
    AccountOwnership,
    InvitationVerificationChallenge,
    Organization,
    OrganizationInvitation,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    SESSION_BINDING_KEY,
    bind_authenticated_session,
)
from organizations.scoped_auth_views import CHALLENGE_SESSION_KEY, NEXT_SESSION_KEY
from organizations.utils import update_organization_settings
from programs.models import Adult, Student

User = get_user_model()
ROOT_DOMAIN = "momentumteam.app"


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN=ROOT_DOMAIN,
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
    SECURE_SSL_REDIRECT=False,
)
class FirstProfileLoginTests(TransactionTestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Profile Team", subdomain="profile-login"
        )
        self.host = "profile-login.momentumteam.app"
        self.url = reverse("tenant_login")
        self.profile = Adult.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Guardian",
            is_parent=True,
            personal_email="guardian@example.test",
        )

    def request_code(self, email="guardian@example.test"):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            response = self.client.post(
                self.url,
                {"action": "request_code", "email": email},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.23",
            )
        return response, send.call_args.args[1] if send.called else None

    def verify(self, code, host=None):
        return self.client.post(
            self.url,
            {"action": "verify_code", "code": code},
            HTTP_HOST=host or self.host,
        )

    def test_verified_profile_creates_one_scoped_account_and_session(self):
        existing = User.objects.create_user(
            username="unrelated", email="guardian@example.test"
        )
        _, code = self.request_code()
        self.assertIsNotNone(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNotNone(self.profile.user_id)
        self.assertNotEqual(self.profile.user_id, existing.pk)
        owner = self.profile.user.account_ownership
        self.assertEqual(owner.organization_id, self.org.pk)
        self.assertEqual(owner.login_email_key, "guardian@example.test")
        self.assertIsNotNone(owner.login_email_verified_at)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.profile.user,
                organization=self.org,
                role="Parent",
                is_active=True,
            ).exists()
        )
        self.assertEqual(self.client.session[SESSION_KEY], str(self.profile.user_id))
        self.assertEqual(
            self.client.session[SESSION_BINDING_KEY]["organization_id"], self.org.pk
        )
        self.assertTrue(
            AuditLog.objects.filter(event=AuditEvent.ACCOUNT_CREATED).exists()
        )
        self.assertEqual(
            AuditLog.objects.filter(
                event=AuditEvent.PROFILE_LINK_CHANGED,
                resource_type="Adult",
                resource_id=str(self.profile.pk),
            ).count(),
            1,
        )
        self.assertEqual(
            self.client.get(
                reverse("profile_dashboard"), HTTP_HOST=self.host
            ).status_code,
            200,
        )
        user_id = self.profile.user_id
        self.client.logout()
        _, code = self.request_code()
        self.verify(code)
        self.assertEqual(self.client.session[SESSION_KEY], str(user_id))
        self.assertEqual(
            AccountOwnership.objects.filter(organization=self.org).count(), 1
        )

    def test_shared_local_profile_address_fails_closed(self):
        Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="GUARDIAN@example.test",
        )
        _, code = self.request_code()
        self.assertIsNone(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)

    def test_profile_change_after_code_denies_creation(self):
        _, code = self.request_code()
        self.profile.personal_email = "replacement@example.test"
        self.profile.save(update_fields=["personal_email"])
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_duplicate_added_after_code_denies_creation(self):
        _, code = self.request_code()
        Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="guardian@example.test",
        )
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)

    def test_last_permitted_code_attempt_succeeds(self):
        _, code = self.request_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(4):
            self.verify(wrong)
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNotNone(self.profile.user_id)

    def test_expired_code_and_attempt_limit_deny_creation(self):
        _, code = self.request_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            self.verify(wrong)
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        _, code = self.request_code()
        from organizations.models import ScopedLoginChallenge

        ScopedLoginChallenge.objects.filter(
            pk=self.client.session[CHALLENGE_SESSION_KEY]
        ).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)

    def test_existing_local_identity_prevents_bootstrap(self):
        other = User.objects.create_user(username="occupied")
        AccountOwnership.objects.create(
            user=other,
            organization=self.org,
            login_email="guardian@example.test",
            login_email_key="guardian@example.test",
        )
        _, code = self.request_code()
        self.assertIsNone(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)

    def test_other_organization_profile_does_not_block_first_login(self):
        other = Organization.objects.create(name="Other", subdomain="profile-other")
        Adult.objects.create(
            organization=other,
            legal_first_name="Other",
            last_name="Guardian",
            is_parent=True,
            personal_email="guardian@example.test",
        )
        _, code = self.request_code()
        self.assertIsNotNone(code)
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNotNone(self.profile.user_id)

    def test_incomplete_or_disabled_profile_cannot_bootstrap(self):
        self.profile.is_incomplete_application_profile = True
        self.profile.save(update_fields=["is_incomplete_application_profile"])
        _, code = self.request_code()
        self.assertIsNone(code)
        self.profile.is_incomplete_application_profile = False
        self.profile.login_enabled = False
        self.profile.save(
            update_fields=["is_incomplete_application_profile", "login_enabled"]
        )
        _, code = self.request_code()
        self.assertIsNone(code)

    def test_student_and_mentor_profiles_create_corresponding_roles(self):
        student = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="student@example.test",
        )
        _, code = self.request_code("student@example.test")
        self.verify(code)
        student.refresh_from_db()
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user_id=student.user_id, organization=self.org, role="Student"
            ).exists()
        )
        self.client.logout()
        mentor = Adult.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Mentor",
            is_mentor=True,
            personal_email="mentor@example.test",
        )
        _, code = self.request_code("mentor@example.test")
        self.verify(code)
        mentor.refresh_from_db()
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user_id=mentor.user_id, organization=self.org, role="Mentor"
            ).exists()
        )

    def test_alumni_can_bootstrap_but_graduated_student_cannot(self):
        student = Student.objects.create(
            organization=self.org,
            legal_first_name="Former",
            last_name="Student",
            graduated=True,
            personal_email="former@example.test",
        )
        _, code = self.request_code("former@example.test")
        self.assertIsNone(code)
        student.refresh_from_db()
        self.assertIsNone(student.user_id)
        alumni = Adult.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Alumni",
            is_alumni=True,
            personal_email="alumni@example.test",
        )
        _, code = self.request_code("alumni@example.test")
        self.verify(code)
        alumni.refresh_from_db()
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user_id=alumni.user_id, organization=self.org, role="Alumni"
            ).exists()
        )

    def test_role_address_policy_is_rechecked_after_code(self):
        _, code = self.request_code()
        update_organization_settings(
            self.org,
            dict(
                {
                    "org_account_enabled": True,
                    "org_email_domain": "team.example.test",
                    "force_parent_org_email": True,
                }
            ),
        )
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)

    def test_inactive_mentor_role_does_not_grant_mentor_group(self):
        self.profile.is_mentor = True
        self.profile.mentor_active = False
        self.profile.save(update_fields=["is_mentor", "mentor_active"])
        _, code = self.request_code()
        self.verify(code)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.user.groups.filter(name="Parent").exists())
        self.assertFalse(self.profile.user.groups.filter(name="Mentor").exists())
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=self.profile.user, role="Mentor", is_active=True
            ).exists()
        )

    def test_challenge_cannot_be_used_from_another_browser_session(self):
        _, code = self.request_code()
        other_client = Client()
        other_session = other_client.session
        original_session = self.client.session
        other_session[CHALLENGE_SESSION_KEY] = original_session[CHALLENGE_SESSION_KEY]
        from organizations.profile_bootstrap import PROFILE_SESSION_KEY

        other_session[PROFILE_SESSION_KEY] = original_session[PROFILE_SESSION_KEY]
        other_session.save()
        other_client.post(
            self.url,
            {"action": "verify_code", "code": code},
            HTTP_HOST=self.host,
        )
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.assertNotIn(SESSION_KEY, other_client.session)

    def test_delivery_failure_invalidates_first_login_challenge(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=0
        ):
            self.client.post(
                self.url,
                {"action": "request_code", "email": "guardian@example.test"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.23",
            )
        from organizations.models import ScopedLoginChallenge
        from organizations.profile_bootstrap import PROFILE_SESSION_KEY

        challenge = ScopedLoginChallenge.objects.get()
        self.assertIsNotNone(challenge.consumed_at)
        self.assertNotIn(PROFILE_SESSION_KEY, self.client.session)

    def test_profile_writer_commits_duplicate_before_verification(self):
        _, code = self.request_code()
        if connection.vendor == "sqlite":
            Student.objects.create(
                organization=self.org,
                legal_first_name="Concurrent",
                last_name="Student",
                personal_email="guardian@example.test",
            )
            self.verify(code)
        else:
            from django.db import transaction

            written, release, verifying = Event(), Event(), Event()

            def insert_profile():
                close_old_connections()
                try:
                    with transaction.atomic():
                        Student.objects.create(
                            organization_id=self.org.pk,
                            legal_first_name="Concurrent",
                            last_name="Student",
                            personal_email="guardian@example.test",
                        )
                        written.set()
                        if not release.wait(10):
                            raise TimeoutError("Verification did not release writer.")
                finally:
                    close_old_connections()

            def verify_code():
                close_old_connections()
                try:
                    verifying.set()
                    return self.verify(code)
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=2) as pool:
                writer = pool.submit(insert_profile)
                try:
                    self.assertTrue(written.wait(10))
                    verification = pool.submit(verify_code)
                    self.assertTrue(verifying.wait(10))
                    self.assertFalse(verification.done())
                finally:
                    release.set()
                writer.result(timeout=10)
                verification.result(timeout=10)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_competing_verified_challenges_create_at_most_one_account(self):
        from organizations.profile_bootstrap import complete_profile_login

        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            challenges = []
            for client in (Client(), Client()):
                client.post(
                    self.url,
                    {"action": "request_code", "email": "guardian@example.test"},
                    HTTP_HOST=self.host,
                    HTTP_CF_CONNECTING_IP="203.0.113.23",
                )
                challenges.append(
                    (
                        client.session.session_key,
                        client.session[CHALLENGE_SESSION_KEY],
                        send.call_args.args[1],
                    )
                )
        barrier = Barrier(2)

        def verify_challenge(details):
            close_old_connections()
            try:
                session_key, challenge_id, code = details
                request = RequestFactory().post(self.url, HTTP_HOST=self.host)
                request.organization = self.org
                request.user = AnonymousUser()
                request.session = SessionStore(session_key=session_key)
                barrier.wait(timeout=10)
                return complete_profile_login(request, challenge_id, code)
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(verify_challenge, challenges))
        self.assertLessEqual(results.count(True), 1)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count(True), 1)
        self.assertEqual(
            AccountOwnership.objects.filter(organization=self.org).count(),
            results.count(True),
        )

    def test_wrong_code_and_foreign_host_do_not_create_account(self):
        other = Organization.objects.create(name="Other", subdomain="profile-other")
        _, code = self.request_code()
        self.verify("000000" if code != "000000" else "111111")
        self.verify(code, host=f"{other.subdomain}.{ROOT_DOMAIN}")
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_audit_failure_rolls_back_new_account_and_link(self):
        _, code = self.request_code()
        with patch("organizations.profile_bootstrap.log_event", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "audit"):
                self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.user_id)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_profile_link_audit_is_recorded_if_legacy_signal_fails(self):
        _, code = self.request_code()
        with patch("audit.service.log_event", return_value=None):
            self.verify(code)
        self.profile.refresh_from_db()
        self.assertIsNotNone(self.profile.user_id)
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.PROFILE_LINK_CHANGED,
                resource_type="Adult",
                resource_id=str(self.profile.pk),
            ).exists()
        )


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN=ROOT_DOMAIN,
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
    SECURE_SSL_REDIRECT=False,
)
class InvitedLeadMentorBootstrapTests(TransactionTestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Inviting Team", subdomain="invite-alpha"
        )
        self.other = Organization.objects.create(
            name="Other Team", subdomain="invite-beta"
        )
        self.inviter = User.objects.create_user(username="inviting-lead")
        UserOrganizationMembership.objects.create(
            user=self.inviter, organization=self.org, role="LeadMentor"
        )
        self.invitation = OrganizationInvitation.objects.create(
            organization=self.org,
            email="invited@example.test",
            role="LeadMentor",
            invited_by=self.inviter,
        )
        self.url = reverse(
            "organizations:accept_invitation", args=[self.invitation.token]
        )
        self.host = "invite-alpha.momentumteam.app"

    def request_code(self):
        with patch(
            "organizations.invitation_bootstrap.send_otp_email", return_value=1
        ) as send:
            response = self.client.post(
                self.url,
                {"action": "request_code"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.8",
            )
        return response, send.call_args.args[1] if send.called else None

    def verify(self, code, host=None):
        return self.client.post(
            self.url,
            {"action": "verify_code", "code": code},
            HTTP_HOST=host or self.host,
        )

    def test_new_account_is_verified_and_bound_without_linking_existing_email(self):
        existing = User.objects.create_user(
            username="existing-other-account", email=self.invitation.email
        )
        AccountOwnership.objects.create(
            user=existing,
            organization=self.other,
            login_email=self.invitation.email,
            login_email_key=self.invitation.email,
        )
        response, code = self.request_code()
        self.assertEqual(response.status_code, 302)
        response = self.verify(code)
        self.assertEqual(response.status_code, 302)
        self.invitation.refresh_from_db()
        user = self.invitation.accepted_by
        self.assertNotEqual(user.pk, existing.pk)
        owner = user.account_ownership
        self.assertEqual(owner.organization_id, self.org.pk)
        self.assertEqual(owner.login_email, self.invitation.email)
        self.assertIsNotNone(owner.login_email_verified_at)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.org, role="LeadMentor", is_active=True
            ).exists()
        )
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))
        self.assertEqual(
            self.client.session[SESSION_BINDING_KEY]["organization_id"], self.org.pk
        )
        self.assertTrue(
            AuditLog.objects.filter(event=AuditEvent.ACCOUNT_CREATED).exists()
        )
        audit = AuditLog.objects.get(event=AuditEvent.LOGIN_ADDRESS_VERIFIED)
        self.assertEqual(
            LoginAddressAuditDetail.objects.get(audit_log=audit).new_address,
            self.invitation.email,
        )
        self.assertEqual(
            self.client.get(
                reverse("profile_dashboard"), HTTP_HOST=self.host
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                reverse("portal_settings"), HTTP_HOST=self.host
            ).status_code,
            200,
        )
        self.verify(code)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.accepted_by_id, user.pk)
        self.assertEqual(
            AccountOwnership.objects.filter(organization=self.org).count(), 1
        )

    def test_forced_mentor_email_policy_blocks_off_domain_invitation(self):
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )

        response, code = self.request_code()

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(code)
        self.assertFalse(
            InvitationVerificationChallenge.objects.filter(
                invitation=self.invitation
            ).exists()
        )

    def test_wrong_code_and_revoked_invitation_do_not_create_account(self):
        _, code = self.request_code()
        wrong = "000000" if code != "000000" else "111111"
        self.verify(wrong)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, OrganizationInvitation.STATUS_PENDING)
        self.invitation.status = OrganizationInvitation.STATUS_DECLINED
        self.invitation.save(update_fields=["status"])
        self.verify(code)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_expired_code_and_attempt_limit_do_not_create_account(self):
        _, code = self.request_code()
        challenge = InvitationVerificationChallenge.objects.get(
            pk=self.client.session["invitation_verification_challenge"]
        )
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            self.verify(wrong)
        self.verify(code)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )
        _, code = self.request_code()
        challenge = InvitationVerificationChallenge.objects.get(
            pk=self.client.session["invitation_verification_challenge"]
        )
        challenge.expires_at = timezone.now() - timedelta(seconds=1)
        challenge.save(update_fields=["expires_at"])
        self.verify(code)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_verification_is_bound_to_session_and_invitation_snapshot(self):
        _, code = self.request_code()
        other_client = Client()
        session = other_client.session
        session["invitation_verification_challenge"] = self.client.session[
            "invitation_verification_challenge"
        ]
        session.save()
        other_client.post(
            self.url, {"action": "verify_code", "code": code}, HTTP_HOST=self.host
        )
        self.invitation.email = "replacement@example.test"
        self.invitation.save(update_fields=["email"])
        self.verify(code)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_audit_failure_rolls_back_creation(self):
        _, code = self.request_code()
        with patch("organizations.invitation_bootstrap.log_event", return_value=None):
            with self.assertRaisesMessage(RuntimeError, "audit"):
                self.verify(code)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, OrganizationInvitation.STATUS_PENDING)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_revoked_inviter_and_missing_client_ip_fail_closed(self):
        response = self.client.post(
            self.url, {"action": "request_code"}, HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(InvitationVerificationChallenge.objects.exists())
        _, code = self.request_code()
        UserOrganizationMembership.objects.filter(user=self.inviter).update(
            is_active=False
        )
        self.verify(code)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_only_authorized_lead_invitations_can_bootstrap(self):
        UserOrganizationMembership.objects.filter(user=self.inviter).update(
            role="Mentor"
        )
        _, code = self.request_code()
        self.assertIsNone(code)
        self.assertFalse(InvitationVerificationChallenge.objects.exists())
        self.invitation.role = "Student"
        self.invitation.save(update_fields=["role"])
        response = self.client.post(
            self.url,
            {"action": "request_code"},
            HTTP_HOST=self.host,
            HTTP_CF_CONNECTING_IP="203.0.113.8",
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )

    def test_bootstrap_requires_csrf_and_disables_referrers(self):
        client = Client(enforce_csrf_checks=True)
        response = client.get(self.url, HTTP_HOST=self.host)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", response["Cache-Control"])
        response = client.post(
            self.url,
            {"action": "request_code"},
            HTTP_HOST=self.host,
            HTTP_CF_CONNECTING_IP="203.0.113.8",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(InvitationVerificationChallenge.objects.exists())

    def test_failed_delivery_invalidates_challenge(self):
        with patch("organizations.invitation_bootstrap.send_otp_email", return_value=0):
            self.client.post(
                self.url,
                {"action": "request_code"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.8",
            )
        challenge = InvitationVerificationChallenge.objects.get()
        self.assertIsNotNone(challenge.consumed_at)
        self.assertNotIn("invitation_verification_challenge", self.client.session)

    def test_competing_verifications_create_at_most_one_account(self):
        from organizations.invitation_bootstrap import complete_invitation

        _, code = self.request_code()
        session_key = self.client.session.session_key
        challenge = self.client.session["invitation_verification_challenge"]
        barrier = Barrier(2)

        def verify(_):
            close_old_connections()
            try:
                request = RequestFactory().post(self.url, HTTP_HOST=self.host)
                request.organization = self.org
                request.user = AnonymousUser()
                request.session = SessionStore(session_key=session_key)
                barrier.wait(timeout=10)
                return complete_invitation(request, self.invitation, challenge, code)
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(verify, range(2)))
        self.assertLessEqual(results.count(True), 1)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count(True), 1)
        self.assertEqual(
            AccountOwnership.objects.filter(organization=self.org).count(),
            results.count(True),
        )

    def test_existing_member_invitation_uses_only_verified_scoped_address(self):
        AccountOwnership.objects.create(
            user=self.inviter,
            organization=self.org,
            login_email="inviter@example.test",
            login_email_key="inviter@example.test",
            login_email_verified_at=timezone.now(),
        )
        member = User.objects.create_user(
            username="invited-member", email="global@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=member, organization=self.org, role="Mentor"
        )
        member_owner = AccountOwnership.objects.create(
            user=member,
            organization=self.org,
            login_email="scoped@example.test",
            login_email_key="scoped@example.test",
            login_email_verified_at=timezone.now(),
        )
        self.client.force_login(self.inviter)
        session = self.client.session
        request = RequestFactory().get("/", HTTP_HOST=self.host)
        request.user = self.inviter
        request.organization = self.org
        request.session = session
        bind_authenticated_session(request)
        session.save()
        with patch("organizations.services.send_invitation_email", return_value=True):
            response = self.client.post(
                reverse("portal_lead_mentors"),
                {"action": "add_lead_mentor", "user_id": member.pk},
                HTTP_HOST=self.host,
            )
        self.assertEqual(response.status_code, 302)
        invitation = OrganizationInvitation.objects.get(email="scoped@example.test")
        self.assertEqual(invitation.organization, self.org)
        self.assertFalse(
            OrganizationInvitation.objects.filter(email="global@example.test").exists()
        )
        member_owner.login_email_verified_at = None
        member_owner.save(update_fields=["login_email_verified_at"])
        with patch("organizations.services.send_invitation_email") as send:
            self.client.post(
                reverse("portal_lead_mentors"),
                {"action": "add_lead_mentor", "user_id": member.pk},
                HTTP_HOST=self.host,
            )
        send.assert_not_called()
        AccountOwnership.objects.filter(pk=member_owner.pk).update(
            login_email="different@example.test", login_email_verified_at=timezone.now()
        )
        with patch("organizations.services.send_invitation_email") as send:
            self.client.post(
                reverse("portal_lead_mentors"),
                {"action": "add_lead_mentor", "user_id": member.pk},
                HTTP_HOST=self.host,
            )
        send.assert_not_called()
        self.assertFalse(
            OrganizationInvitation.objects.filter(
                email="different@example.test"
            ).exists()
        )

    def test_existing_tenant_identity_is_not_taken_over(self):
        existing = User.objects.create_user(username="existing-tenant")
        AccountOwnership.objects.create(
            user=existing,
            organization=self.org,
            login_email=self.invitation.email,
            login_email_key=self.invitation.email,
        )
        _, code = self.request_code()
        self.verify(code)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, OrganizationInvitation.STATUS_PENDING)
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=existing, role="LeadMentor"
            ).exists()
        )
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_feature_disabled_and_foreign_host_cannot_bootstrap(self):
        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            response = self.client.post(
                self.url,
                {"action": "request_code"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.8",
            )
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )
        _, code = self.request_code()
        self.verify(code, host="invite-beta.momentumteam.app")
        self.assertFalse(
            AccountOwnership.objects.filter(organization=self.org).exists()
        )


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN=ROOT_DOMAIN,
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
    SECURE_SSL_REDIRECT=False,
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
)
class ScopedAuthenticationEntryPointTests(TransactionTestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(name="Alpha", subdomain="auth-alpha")
        self.beta = Organization.objects.create(name="Beta", subdomain="auth-beta")
        self.alpha_user, self.alpha_owner = self.make_owner(
            "scoped-alpha", "shared@example.test", self.alpha
        )
        self.beta_user, self.beta_owner = self.make_owner(
            "scoped-beta", "shared@example.test", self.beta
        )
        self.platform_user, self.platform_owner = self.make_owner(
            "scoped-platform", "platform@example.test", None, platform=True
        )
        self.tenant_client = Client()
        self.other_tenant_client = Client()
        self.platform_client = Client()

    def make_owner(self, username, email, organization, *, platform=False):
        if platform:
            user = User.objects.create_superuser(username=username, email="")
        else:
            user = User.objects.create_user(username=username, email="")
        ownership = AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=email,
            login_email_key=normalize_login_email(email),
        )
        if organization is not None:
            UserOrganizationMembership.objects.create(
                user=user, organization=organization, role="Mentor", is_active=True
            )
        return user, ownership

    def request_code(self, client, url_name, host, email, *, next_url=None):
        data = {"action": "request_code", "email": email}
        if next_url is not None:
            data["next"] = next_url
        return client.post(
            reverse(url_name),
            data,
            HTTP_HOST=host,
            REMOTE_ADDR="192.0.2.20",
            HTTP_CF_CONNECTING_IP="203.0.113.20",
            follow=True,
        )

    def verify_code(self, client, url_name, host, code):
        return client.post(
            reverse(url_name),
            {"action": "verify_code", "code": code},
            HTTP_HOST=host,
            REMOTE_ADDR="192.0.2.20",
        )

    @override_settings(DEFAULT_REPLY_TO_EMAIL="platform-support@example.test")
    def test_login_branding_and_portal_contact_are_organization_specific(self):
        self.alpha.set_setting("contact_email", "portal@example.test")
        update_organization_settings(
            self.alpha,
            {
                "email_settings": {
                    "wordmark_url": "https://example.test/alpha.png",
                    "contact_email": "branding@example.test",
                }
            },
        )
        response = self.tenant_client.get(
            reverse("tenant_login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )
        self.assertContains(response, 'src="https://example.test/alpha.png"')
        self.assertContains(response, 'href="mailto:branding@example.test"')
        self.assertNotContains(response, "portal@example.test")

        response = self.other_tenant_client.get(
            reverse("tenant_login"), HTTP_HOST=f"auth-beta.{ROOT_DOMAIN}"
        )
        self.assertNotContains(response, 'class="bi bi-buildings d-block fs-1 mb-2"')
        self.assertNotContains(response, 'alt="Beta logo"')
        self.assertNotContains(response, "portal@example.test")
        self.assertNotContains(response, "branding@example.test")
        self.assertContains(response, 'href="mailto:platform-support@example.test"')

    def test_pending_login_prioritizes_code_for_known_and_unknown_addresses(self):
        for address in ("shared@example.test", "unknown@example.test"):
            with self.subTest(address=address):
                client = Client()
                with patch(
                    "organizations.scoped_login_delivery.send_otp_email", return_value=1
                ):
                    response = self.request_code(
                        client,
                        "tenant_login",
                        f"auth-alpha.{ROOT_DOMAIN}",
                        address,
                    )
                content = response.content.decode()
                self.assertLess(
                    content.index('value="verify_code"'),
                    content.index('value="request_code"'),
                )
                self.assertContains(response, '<details class="mb-4">')
                self.assertContains(response, "Request another code or change email")
                self.assertContains(response, "If you&#x27;re eligible", count=1)
                self.assertGreater(
                    content.index("If you&#x27;re eligible"),
                    content.index('class="card-body p-4"'),
                )
                self.assertNotContains(response, address)

    def test_scoped_routes_are_disabled_by_default(self):
        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            tenant_response = self.tenant_client.get(
                reverse("tenant_login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
            )
            platform_response = self.platform_client.get(
                reverse("platform_admin:login"), HTTP_HOST=ROOT_DOMAIN
            )
            legacy_response = self.tenant_client.get(
                "/accounts/login/", HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
            )
            admin_response = self.platform_client.get(
                "/admin/login/", HTTP_HOST=ROOT_DOMAIN
            )

        self.assertEqual(tenant_response.status_code, 404)
        self.assertEqual(platform_response.status_code, 404)
        self.assertEqual(legacy_response.status_code, 200)
        self.assertEqual(admin_response.status_code, 302)
        self.assertEqual(urlsplit(admin_response.url).path, reverse("account_login"))

    def test_legacy_authentication_is_inaccessible_when_scoped(self):
        with self.assertRaises(Resolver404):
            resolve("/accounts/login/", urlconf="momentum.scoped_urls")
        for host, login_name in (
            (f"auth-alpha.{ROOT_DOMAIN}", "tenant_login"),
            (ROOT_DOMAIN, "platform_admin:login"),
        ):
            with self.subTest(host=host):
                client = Client()
                response = client.get(
                    "/accounts/login/",
                    {"next": "/profile/?tab=1&other=2"},
                    HTTP_HOST=host,
                )
                self.assertEqual(urlsplit(response.url).path, reverse(login_name))
                self.assertEqual(
                    parse_qs(urlsplit(response.url).query)["next"],
                    ["/profile/?tab=1&other=2"],
                )
                for path in (
                    "/accounts/login/",
                    "/accounts/login/code/request/",
                    "/accounts/login/code/confirm/",
                    "/accounts/password/reset/",
                    "/accounts/email/",
                ):
                    with self.subTest(path=path):
                        self.assertEqual(
                            client.post(path, HTTP_HOST=host).status_code, 404
                        )
                self.assertEqual(
                    client.get("/accounts/email/", HTTP_HOST=host).status_code, 404
                )

    def test_admin_login_uses_scoped_platform_login_not_passwords(self):
        client = Client()
        self.platform_user.set_password("local-test-password")
        self.platform_user.save(update_fields=["password"])
        response = client.get(
            "/admin/login/", {"next": "/admin/"}, HTTP_HOST=ROOT_DOMAIN
        )
        self.assertEqual(urlsplit(response.url).path, reverse("platform_admin:login"))
        self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], ["/admin/"])
        self.assertEqual(
            client.post(
                "/admin/login/",
                {"username": self.platform_user.username},
                HTTP_HOST=ROOT_DOMAIN,
            ).status_code,
            404,
        )
        self.assertNotIn(SESSION_KEY, client.session)
        self.assertEqual(
            client.get(
                "/admin/login/", HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
            ).status_code,
            404,
        )

    def test_scoped_platform_session_can_use_django_admin(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            self.request_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                "platform@example.test",
            )
            self.verify_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                send.call_args.args[1],
            )
        self.assertEqual(
            self.platform_client.get("/admin/", HTTP_HOST=ROOT_DOMAIN).status_code, 200
        )
        response = self.platform_client.get("/admin/login/", HTTP_HOST=ROOT_DOMAIN)
        self.assertRedirects(response, "/admin/", fetch_redirect_response=False)

    def test_scoped_login_links_and_logout_use_current_host(self):
        for host, login_name in (
            (f"auth-alpha.{ROOT_DOMAIN}", "tenant_login"),
            (ROOT_DOMAIN, "platform_admin:login"),
        ):
            with self.subTest(host=host):
                response = Client().get(reverse(login_name), HTTP_HOST=host)
                self.assertContains(response, f'href="{reverse(login_name)}"')
                self.assertNotContains(response, 'href="/accounts/login/"')

        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            self.verify_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                send.call_args.args[1],
            )
        response = self.tenant_client.get(
            reverse("tenant_login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )
        self.assertContains(response, f'action="{reverse("tenant_logout")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertNotContains(response, 'href="/accounts/logout/"')

    def test_scoped_navigation_and_anonymous_redirects(self):
        tenant = f"auth-alpha.{ROOT_DOMAIN}"
        tenant_response = self.tenant_client.get(
            "/profile/?tab=1&other=2", HTTP_HOST=tenant
        )
        self.assertEqual(urlsplit(tenant_response.url).path, reverse("tenant_login"))
        self.assertEqual(
            parse_qs(urlsplit(tenant_response.url).query)["next"],
            ["/profile/?tab=1&other=2"],
        )
        platform_response = self.platform_client.get(
            reverse("platform_admin:dashboard"), HTTP_HOST=ROOT_DOMAIN
        )
        self.assertEqual(
            urlsplit(platform_response.url).path, reverse("platform_admin:login")
        )
        landing = self.platform_client.get("/", HTTP_HOST=ROOT_DOMAIN)
        self.assertContains(landing, 'href="/#teams"')
        self.assertContains(landing, reverse("platform_admin:login"))
        self.assertNotContains(landing, 'href="/accounts/login/"')
        calendar = self.tenant_client.get(
            reverse("calendar_feeds:calendar_view"), HTTP_HOST=tenant
        )
        self.assertContains(calendar, reverse("tenant_login"))

    def test_legacy_login_redirect_does_not_authorize_external_next(self):
        response = self.tenant_client.get(
            "/accounts/login/",
            {"next": "https://attacker.example/"},
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["next_url"], reverse("profile_dashboard"))

    def test_unbound_session_offers_scoped_reauthentication(self):
        client = Client()
        client.force_login(self.alpha_user)
        response = client.get("/profile/?tab=1", HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}")
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, reverse("tenant_login"), status_code=403)
        self.assertNotEqual(
            client.post("/profile/", HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}").status_code,
            302,
        )
        login_page = client.get(
            reverse("tenant_login"),
            {"next": "/profile/?tab=1"},
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )
        self.assertEqual(
            parse_qs(urlsplit(login_page.context["reauth_login_url"]).query)["next"],
            ["/profile/?tab=1"],
        )
        logout = client.post(
            reverse("tenant_logout"),
            {"next": login_page.context["reauth_login_url"]},
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )
        self.assertEqual(logout.url, login_page.context["reauth_login_url"])
        self.assertNotIn(SESSION_KEY, client.session)

    def test_scoped_logout_requires_post_and_csrf(self):
        for host, user, login_name, logout_name in (
            (
                f"auth-alpha.{ROOT_DOMAIN}",
                self.alpha_user,
                "tenant_login",
                "tenant_logout",
            ),
            (
                ROOT_DOMAIN,
                self.platform_user,
                "platform_admin:login",
                "platform_admin:logout",
            ),
        ):
            with self.subTest(host=host):
                client = Client(enforce_csrf_checks=True)
                client.force_login(user)
                login_page = client.get(reverse(login_name), HTTP_HOST=host)
                token = login_page.cookies[settings.CSRF_COOKIE_NAME].value
                self.assertEqual(
                    client.get(reverse(logout_name), HTTP_HOST=host).status_code, 405
                )
                self.assertEqual(
                    client.post(reverse(logout_name), HTTP_HOST=host).status_code, 403
                )
                self.assertIn(SESSION_KEY, client.session)
                response = client.post(
                    reverse(logout_name),
                    {"csrfmiddlewaretoken": token},
                    HTTP_HOST=host,
                )
                self.assertEqual(response.status_code, 302)
                self.assertNotIn(SESSION_KEY, client.session)

    def test_scoped_session_cannot_be_reused_on_another_host(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            self.verify_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                send.call_args.args[1],
            )
        self.assertEqual(
            self.tenant_client.get(
                "/profile/", HTTP_HOST=f"auth-beta.{ROOT_DOMAIN}"
            ).status_code,
            403,
        )
        self.assertEqual(
            self.tenant_client.get(
                "/platform-admin/", HTTP_HOST=ROOT_DOMAIN
            ).status_code,
            403,
        )

    def test_legacy_provisioning_fails_closed_in_scoped_mode(self):
        from momentum.adapter import _find_or_provision_user_for_email

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("shared@example.test")

    def test_tenant_and_platform_auth_cookies_are_host_only(self):
        endpoints = (
            ("tenant_login", f"auth-alpha.{ROOT_DOMAIN}", "shared@example.test"),
            ("platform_admin:login", ROOT_DOMAIN, "platform@example.test"),
        )
        for url_name, host, email in endpoints:
            with self.subTest(host=host):
                client = Client()
                login_page = client.get(reverse(url_name), HTTP_HOST=host)
                csrf_cookie = login_page.cookies[settings.CSRF_COOKIE_NAME]
                self.assertEqual(csrf_cookie["domain"], "")

                with patch(
                    "organizations.scoped_auth_views.request_scoped_login_code",
                    return_value="00000000-0000-0000-0000-000000000001",
                ):
                    response = client.post(
                        reverse(url_name),
                        {"action": "request_code", "email": email},
                        HTTP_HOST=host,
                        REMOTE_ADDR="192.0.2.20",
                        HTTP_CF_CONNECTING_IP="203.0.113.20",
                    )

                self.assertEqual(response.status_code, 302)
                session_cookie = response.cookies[settings.SESSION_COOKIE_NAME]
                self.assertEqual(session_cookie["domain"], "")

    def test_same_email_resolves_only_to_the_host_organization(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            alpha_response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            alpha_code = send_otp_email.call_args.args[1]
            alpha_login = self.verify_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                alpha_code,
            )

            beta_response = self.request_code(
                self.other_tenant_client,
                "tenant_login",
                f"auth-beta.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            beta_code = send_otp_email.call_args.args[1]
            beta_login = self.verify_code(
                self.other_tenant_client,
                "tenant_login",
                f"auth-beta.{ROOT_DOMAIN}",
                beta_code,
            )

        self.assertEqual(alpha_response.status_code, 200)
        self.assertEqual(beta_response.status_code, 200)
        self.assertEqual(alpha_login.status_code, 302)
        self.assertEqual(beta_login.status_code, 302)
        self.assertEqual(alpha_login.wsgi_request.user.pk, self.alpha_user.pk)
        self.assertEqual(beta_login.wsgi_request.user.pk, self.beta_user.pk)
        self.assertEqual(
            alpha_login.wsgi_request.session[SESSION_BINDING_KEY]["organization_id"],
            self.alpha.pk,
        )
        self.assertEqual(
            beta_login.wsgi_request.session[SESSION_BINDING_KEY]["organization_id"],
            self.beta.pk,
        )
        for cookie_name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
            with self.subTest(cookie=cookie_name):
                self.assertEqual(self.tenant_client.cookies[cookie_name]["domain"], "")
        self.alpha_owner.refresh_from_db()
        self.beta_owner.refresh_from_db()
        self.assertIsNotNone(self.alpha_owner.login_email_verified_at)
        self.assertIsNotNone(self.beta_owner.login_email_verified_at)
        self.assertEqual(send_otp_email.call_count, 2)

    def test_platform_login_uses_only_root_platform_ownership(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            response = self.request_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                "platform@example.test",
            )
            code = send_otp_email.call_args.args[1]
            login_response = self.verify_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                code,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(login_response.url, reverse("platform_admin:dashboard"))
        self.assertEqual(login_response.wsgi_request.user.pk, self.platform_user.pk)
        binding = login_response.wsgi_request.session[SESSION_BINDING_KEY]
        self.assertIsNone(binding["organization_id"])

        tenant_host_response = self.platform_client.get(
            reverse("platform_admin:login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )
        self.assertEqual(tenant_host_response.status_code, 404)

    def test_unknown_and_cross_scope_emails_get_the_same_generic_response(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            tenant_unknown = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "platform@example.test",
            )
            platform_unknown = self.request_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                "shared@example.test",
            )

        self.assertEqual(tenant_unknown.status_code, 200)
        self.assertEqual(platform_unknown.status_code, 200)
        self.assertContains(tenant_unknown, "If you&#x27;re eligible")
        self.assertContains(platform_unknown, "If you&#x27;re eligible")
        self.assertEqual(send_otp_email.call_count, 0)
        self.assertTrue(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))
        self.assertTrue(self.platform_client.session.get(CHALLENGE_SESSION_KEY))

    def test_delivery_failure_keeps_the_public_response_generic(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email",
            side_effect=RuntimeError("mail failure for shared@example.test"),
        ):
            response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "If you&#x27;re eligible")
        self.assertNotContains(response, "shared@example.test")
        self.assertNotContains(response, "mail failure")
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))
        self.assertNotIn(NEXT_SESSION_KEY, self.tenant_client.session)

    def test_failed_requests_look_the_same_as_an_unknown_email(self):
        host = f"auth-alpha.{ROOT_DOMAIN}"

        def observe(email):
            client = Client()
            requested = self.request_code(
                client, "tenant_login", host, email, next_url="/profile/"
            )
            rejected = self.verify_code(client, "tenant_login", host, "000000")
            return (
                requested.redirect_chain,
                requested.context["has_pending_code"],
                rejected.status_code,
                rejected.url,
            )

        unknown = observe("nobody@example.test")
        with patch(
            "organizations.scoped_login_delivery.send_otp_email",
            side_effect=RuntimeError("mail failure"),
        ):
            undelivered = observe("shared@example.test")
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code",
            side_effect=LoginRateLimitExceeded,
        ):
            rate_limited = observe("shared@example.test")

        self.assertTrue(unknown[1])
        self.assertEqual(undelivered, unknown)
        self.assertEqual(rate_limited, unknown)

    def test_invalid_email_request_does_not_create_challenge_or_next_state(self):
        response = self.request_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            "not-an-email",
            next_url="/profile/",
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(CHALLENGE_SESSION_KEY, self.tenant_client.session)
        self.assertNotIn(NEXT_SESSION_KEY, self.tenant_client.session)

    def test_rate_limited_request_does_not_create_challenge_or_next_state(self):
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code",
            side_effect=LoginRateLimitExceeded,
        ):
            response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
                next_url="/profile/",
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(CHALLENGE_SESSION_KEY, self.tenant_client.session)
        self.assertNotIn(NEXT_SESSION_KEY, self.tenant_client.session)

    def test_failed_replacement_request_clears_stale_challenge_and_next_state(self):
        failures = ("invalid_email", "rate_limited", "delivery_failure")
        for failure in failures:
            with self.subTest(failure=failure):
                client = Client()
                with patch(
                    "organizations.scoped_login_delivery.send_otp_email",
                    return_value=1,
                ):
                    self.request_code(
                        client,
                        "tenant_login",
                        f"auth-alpha.{ROOT_DOMAIN}",
                        "shared@example.test",
                        next_url="/profile/",
                    )

                if failure == "invalid_email":
                    self.request_code(
                        client,
                        "tenant_login",
                        f"auth-alpha.{ROOT_DOMAIN}",
                        "not-an-email",
                        next_url="/other/",
                    )
                elif failure == "rate_limited":
                    with patch(
                        "organizations.scoped_auth_views.request_scoped_login_code",
                        side_effect=LoginRateLimitExceeded,
                    ):
                        self.request_code(
                            client,
                            "tenant_login",
                            f"auth-alpha.{ROOT_DOMAIN}",
                            "shared@example.test",
                            next_url="/other/",
                        )
                else:
                    with patch(
                        "organizations.scoped_login_delivery.send_otp_email",
                        side_effect=RuntimeError("mail failure"),
                    ):
                        self.request_code(
                            client,
                            "tenant_login",
                            f"auth-alpha.{ROOT_DOMAIN}",
                            "shared@example.test",
                            next_url="/other/",
                        )

                stale_state = {
                    key
                    for key in (CHALLENGE_SESSION_KEY, NEXT_SESSION_KEY)
                    if key in client.session
                }
                self.assertFalse(stale_state)

    def test_external_next_is_rejected_and_invalid_code_does_not_authenticate(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
                next_url="https://attacker.example/",
            )
            code = send_otp_email.call_args.args[1]

        wrong_code = "000000" if code != "000000" else "111111"
        failed = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            wrong_code,
        )
        self.assertEqual(failed.status_code, 302)
        self.assertNotIn(SESSION_KEY, self.tenant_client.session)

        success = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            code,
        )
        self.assertEqual(success.status_code, 302)
        self.assertEqual(success.url, reverse("profile_dashboard"))

    def test_invitation_continuation_survives_scoped_code_login(self):
        invitation = OrganizationInvitation.objects.create(
            organization=self.alpha,
            email="shared@example.test",
            role="LeadMentor",
        )
        invitation_path = reverse(
            "organizations:accept_invitation", args=[invitation.token]
        )
        invitation_response = self.tenant_client.get(
            f"{invitation_path}?source=mail",
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )
        self.assertEqual(invitation_response.status_code, 200)
        continuation = parse_qs(
            urlsplit(invitation_response.context["login_continuation_url"]).query
        )["next"][0]

        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
                next_url=continuation,
            )
            code = send_otp_email.call_args.args[1]
        login_response = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            code,
        )
        accept_response = self.tenant_client.post(
            invitation_path, HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )

        self.assertEqual(login_response.url, continuation)
        self.assertEqual(accept_response.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, OrganizationInvitation.STATUS_ACCEPTED)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.alpha_user,
                organization=self.alpha,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )

    def test_logout_post_ends_unbound_legacy_session(self):
        self.tenant_client.force_login(self.alpha_user)
        self.assertIn(SESSION_KEY, self.tenant_client.session)

        response = self.tenant_client.post(
            reverse("tenant_logout"),
            {"next": "https://attacker.example/"},
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("tenant_login"))
        self.assertNotIn(SESSION_KEY, self.tenant_client.session)
        self.assertNotIn(SESSION_BINDING_KEY, self.tenant_client.session)

    def test_login_uses_cloudflare_ip_and_ignores_forwarded_headers(self):
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code",
            return_value="00000000-0000-0000-0000-000000000001",
        ) as request_scoped_login_code:
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
                REMOTE_ADDR="192.0.2.20",
                HTTP_CF_CONNECTING_IP="198.51.100.55",
                HTTP_X_FORWARDED_FOR="203.0.113.99",
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("tenant_login"))
        self.assertEqual(
            request_scoped_login_code.call_args.kwargs["client_ip"], "198.51.100.55"
        )

    def test_login_without_cloudflare_ip_fails_closed_before_challenge(self):
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code"
        ) as request_scoped_login_code:
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
                REMOTE_ADDR="192.0.2.20",
            )

        self.assertRedirects(
            response,
            "/login/?next=%2Fprofile%2F",
            fetch_redirect_response=False,
        )
        request_scoped_login_code.assert_not_called()
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))

    def test_scoped_login_diagnostics_correlate_delivery_without_secrets(self):
        host = f"auth-alpha.{ROOT_DOMAIN}"
        with (
            self.assertLogs("organizations", level="INFO") as logs,
            patch(
                "organizations.scoped_login_delivery.send_otp_email", return_value=1
            ) as send,
        ):
            self.request_code(
                self.tenant_client, "tenant_login", host, "shared@example.test"
            )
            code = send.call_args.args[1]
            session_key = self.tenant_client.session.session_key
            challenge_id = self.tenant_client.session[CHALLENGE_SESSION_KEY]
            self.verify_code(self.tenant_client, "tenant_login", host, code)

        output = "\n".join(logs.output)
        self.assertIn("outcome=delivery_started", output)
        self.assertIn("outcome=backend_accepted", output)
        self.assertIn("outcome=challenge_issued", output)
        self.assertIn("outcome=verification_succeeded", output)
        traces = [
            re.search(r"trace_id=([0-9a-f]{32})", line).group(1)
            for line in logs.output
            if "outcome=backend_accepted" in line or "outcome=challenge_issued" in line
        ]
        self.assertEqual(len(traces), 2)
        self.assertEqual(traces[0], traces[1])
        for secret in (
            "shared@example.test",
            session_key,
            challenge_id,
            host,
            "203.0.113.20",
        ):
            self.assertNotIn(secret, output)
        self.assertNotRegex(
            output, r"(?<![A-Za-z0-9])" + re.escape(code) + r"(?![A-Za-z0-9])"
        )

    def test_scoped_login_diagnostics_explain_no_recipient_and_rate_limit(self):
        host = f"auth-alpha.{ROOT_DOMAIN}"
        with (
            self.assertLogs("organizations", level="INFO") as logs,
            patch("organizations.scoped_login_delivery.send_otp_email", return_value=1),
        ):
            for _ in range(6):
                response = self.request_code(
                    self.tenant_client, "tenant_login", host, "unknown@example.test"
                )
        self.assertContains(response, "If you&#x27;re eligible")
        output = "\n".join(logs.output)
        self.assertIn("outcome=no_eligible_recipient", output)
        self.assertIn("outcome=rate_limited", output)
        self.assertIn("limit=email", output)
        self.assertNotIn("unknown@example.test", output)
        self.assertNotIn("203.0.113.20", output)

    def test_scoped_login_diagnostics_explain_ip_and_delivery_failures_safely(self):
        host = f"auth-alpha.{ROOT_DOMAIN}"
        with self.assertLogs("organizations", level="INFO") as logs:
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST=host,
                REMOTE_ADDR="192.0.2.20",
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("outcome=client_ip_unavailable", "\n".join(logs.output))

        with (
            self.assertLogs("organizations", level="INFO") as logs,
            patch(
                "organizations.scoped_login_delivery.send_otp_email",
                side_effect=RuntimeError("secret code and recipient"),
            ),
        ):
            response = self.request_code(
                self.tenant_client, "tenant_login", host, "shared@example.test"
            )
        self.assertContains(response, "If you&#x27;re eligible")
        output = "\n".join(logs.output)
        self.assertIn("outcome=delivery_failed", output)
        self.assertIn("RuntimeError", output)
        self.assertNotIn("secret code and recipient", output)
        self.assertNotIn("shared@example.test", output)
        traces = [
            re.search(r"trace_id=([0-9a-f]{32})", line).group(1)
            for line in logs.output
            if "Login code delivery failed" in line or "outcome=delivery_failed" in line
        ]
        self.assertEqual(len(traces), 2)
        self.assertEqual(traces[0], traces[1])

    def test_scoped_login_diagnostics_classify_combined_limits_and_bad_codes(self):
        host = f"auth-alpha.{ROOT_DOMAIN}"
        with (
            self.assertLogs("organizations", level="INFO") as logs,
            patch(
                "organizations.scoped_auth_views.request_scoped_login_code",
                side_effect=LoginRateLimitExceeded(
                    "sensitive exception text", ip_limited=True, email_limited=True
                ),
            ),
        ):
            response = self.request_code(
                self.tenant_client, "tenant_login", host, "shared@example.test"
            )
            self.verify_code(self.tenant_client, "tenant_login", host, "not-a-code")
        self.assertContains(response, "If you&#x27;re eligible")
        output = "\n".join(logs.output)
        self.assertIn("outcome=rate_limited", output)
        self.assertIn("limit=ip_and_email", output)
        self.assertIn("outcome=invalid_code_format", output)
        self.assertNotIn("sensitive exception text", output)
        self.assertNotIn("shared@example.test", output)
        self.assertNotIn("not-a-code", output)

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.dummy.EmailBackend",
                "OPTIONS": {},
            }
        }
    )
    def test_scoped_login_diagnostics_identify_dummy_backend(self):
        with self.assertLogs("organizations", level="INFO") as logs:
            response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )
        self.assertContains(response, "If you&#x27;re eligible")
        output = "\n".join(logs.output)
        self.assertIn("outcome=backend_accepted", output)
        self.assertIn("backend=dummy", output)
        self.assertNotIn("shared@example.test", output)

    @override_settings(
        DEBUG=True,
        LOCAL_LOGIN_IP_ENABLED=True,
        ALLOWED_HOSTS=[".localhost"],
        DEFAULT_FROM_EMAIL="no-reply@example.test",
        NOTIFICATION_FROM_EMAIL="",
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.console.EmailBackend",
                "OPTIONS": {},
            }
        },
    )
    def test_local_login_without_cloudflare_header_delivers_usable_console_code(self):
        output = StringIO()
        with patch("sys.stdout", output):
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST="auth-alpha.localhost",
                REMOTE_ADDR="127.0.0.1",
            )
        self.assertEqual(response.status_code, 302)
        match = re.search(r"Your login code is:\s+([0-9]{6})\b", output.getvalue())
        self.assertIsNotNone(match)
        response = self.verify_code(
            self.tenant_client, "tenant_login", "auth-alpha.localhost", match.group(1)
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            int(self.tenant_client.session[SESSION_KEY]), self.alpha_user.pk
        )
        self.make_owner("beta-only", "beta-only@example.test", self.beta)
        output = StringIO()
        with patch("sys.stdout", output):
            response = self.other_tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "beta-only@example.test"},
                HTTP_HOST="auth-alpha.localhost",
                REMOTE_ADDR="127.0.0.1",
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn(SESSION_KEY, self.other_tenant_client.session)
