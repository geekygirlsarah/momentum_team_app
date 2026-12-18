from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.db import OperationalError, close_old_connections, connection
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    InvitationVerificationChallenge,
    Organization,
    OrganizationInvitation,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    SESSION_BINDING_KEY,
    bind_authenticated_session,
)
from organizations.scoped_auth_views import CHALLENGE_SESSION_KEY

User = get_user_model()
ROOT_DOMAIN = "momentumteam.app"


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
            name="Inviting Team", slug="invite-alpha", subdomain="invite-alpha"
        )
        self.other = Organization.objects.create(
            name="Other Team", slug="invite-beta", subdomain="invite-beta"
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
        self.alpha = Organization.objects.create(
            name="Alpha", slug="auth-alpha", subdomain="auth-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="auth-beta", subdomain="auth-beta"
        )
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

    def test_scoped_routes_are_disabled_by_default(self):
        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            tenant_response = self.tenant_client.get(
                reverse("tenant_login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
            )
            platform_response = self.platform_client.get(
                reverse("platform_admin:login"), HTTP_HOST=ROOT_DOMAIN
            )

        self.assertEqual(tenant_response.status_code, 404)
        self.assertEqual(platform_response.status_code, 404)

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
        self.assertContains(tenant_unknown, "If an eligible account exists")
        self.assertContains(platform_unknown, "If an eligible account exists")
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
        self.assertContains(response, "If an eligible account exists")
        self.assertNotContains(response, "shared@example.test")
        self.assertNotContains(response, "mail failure")
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))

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

        self.assertEqual(response.status_code, 200)
        request_scoped_login_code.assert_not_called()
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))
