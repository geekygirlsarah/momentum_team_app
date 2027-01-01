from datetime import timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model, login
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from momentum.middleware import OrganizationMiddleware
from organizations.login_address_reservation import reserve_login_address
from organizations.login_challenge import issue_challenge
from organizations.login_email_recovery import (
    RecoveryCodeDeliveryError,
    RecoveryNoticeDeliveryError,
    RecoveryWaitingPeriod,
    deliver_login_email_recovery_code,
    issue_login_email_recovery_code,
    request_login_email_recovery,
    review_login_email_recovery,
    start_self_service_login_email_change,
    verify_login_email_recovery,
)
from organizations.models import (
    AccountOwnership,
    LoginEmailChangeRequest,
    LoginEmailRecoveryChallenge,
    Organization,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    ScopedSessionGuardMiddleware,
    bind_authenticated_session,
)
from organizations.utils import update_organization_settings


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
)
class LoginEmailRecoveryTests(TransactionTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="recovery-alpha"
        )
        self.beta = Organization.objects.create(name="Beta", subdomain="recovery-beta")
        self.user, self.owner = self.make_owner(
            "recovery-user", self.alpha, "old@example.test", verified=True
        )
        self.lead = self.make_staff("recovery-lead", self.alpha)
        self.other_lead = self.make_staff("recovery-other-lead", self.alpha)
        self.foreign_lead = self.make_staff("recovery-foreign-lead", self.beta)

    def make_owner(self, username, organization, email=None, verified=False):
        user = get_user_model().objects.create_user(username=username)
        owner = AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=email,
            login_email_key=email.casefold() if email else None,
            login_email_verified_at=timezone.now() if verified else None,
        )
        if organization is not None:
            UserOrganizationMembership.objects.create(
                user=user, organization=organization, role="Mentor"
            )
        return user, owner

    def make_staff(self, username, organization):
        user = get_user_model().objects.create_user(username=username)
        UserOrganizationMembership.objects.create(
            user=user, organization=organization, role="LeadMentor"
        )
        return user

    def request(self, user, host="recovery-alpha.momentumteam.app", *, bind=False):
        request = self.factory.post("/login-email-recovery/", HTTP_HOST=host)
        request.session = SessionStore()
        request.session.create()
        request.user = AnonymousUser()
        OrganizationMiddleware(lambda req: None)(request)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        if bind:
            bind_authenticated_session(request)
        request.session.save()
        return request

    def make_self_service_recovery(self, request, new_email="new@example.test"):
        current = issue_challenge(
            request, self.owner.login_email, client_ip="192.0.2.1"
        )
        return start_self_service_login_email_change(
            request,
            current.challenge_id,
            current.code,
            new_email,
            client_ip="192.0.2.1",
        )

    def test_self_service_requires_current_and_new_address_codes_then_invalidates_session(
        self,
    ):
        request = self.request(self.user, bind=True)
        issued = self.make_self_service_recovery(request)

        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")
        self.assertEqual(issued.recipient, "new@example.test")
        challenge = LoginEmailRecoveryChallenge.objects.get(pk=issued.challenge_id)
        self.assertNotIn(issued.code, challenge.code_digest)
        with patch(
            "organizations.login_email_recovery.send_otp_email", return_value=1
        ) as send_otp_email:
            self.assertEqual(
                deliver_login_email_recovery_code(request, issued), issued.challenge_id
            )
        send_otp_email.assert_called_once_with(
            "new@example.test",
            issued.code,
            organization=self.alpha,
            expires_in="10 minutes",
        )

        self.assertTrue(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )
        self.assertFalse(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "new@example.test")
        self.assertEqual(self.owner.login_email_key, "new@example.test")
        self.assertIsNotNone(self.owner.login_email_verified_at)
        self.assertEqual(
            ScopedSessionGuardMiddleware(lambda req: None)(request).status_code, 403
        )

        audit = AuditLog.objects.get(event=AuditEvent.LOGIN_ADDRESS_REPLACED)
        detail = LoginAddressAuditDetail.objects.get(audit_log=audit)
        self.assertEqual(detail.old_address, "old@example.test")
        self.assertEqual(detail.new_address, "new@example.test")
        self.assertNotIn("old@example.test", str(audit.before))
        self.assertNotIn("new@example.test", str(audit.after))
        self.assertEqual(audit.actor_id, self.user.pk)

    def test_delivery_failure_consumes_challenge_and_does_not_log_address(self):
        request = self.request(self.user, bind=True)
        issued = self.make_self_service_recovery(request)
        with self.assertLogs(
            "organizations.login_email_recovery", level="ERROR"
        ) as logs:
            with patch(
                "organizations.login_email_recovery.send_otp_email",
                side_effect=RuntimeError("mail transport failure"),
            ):
                with self.assertRaises(RecoveryCodeDeliveryError):
                    deliver_login_email_recovery_code(request, issued)
        challenge = LoginEmailRecoveryChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNotNone(challenge.consumed_at)
        self.assertNotIn("new@example.test", " ".join(logs.output))
        self.assertFalse(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_proposed_address_code_is_limited_to_five_attempts(self):
        request = self.request(self.user, bind=True)
        issued = self.make_self_service_recovery(request)
        wrong_code = "000000" if issued.code != "000000" else "111111"

        for _ in range(5):
            self.assertFalse(
                verify_login_email_recovery(
                    request,
                    issued.recovery_id,
                    issued.challenge_id,
                    wrong_code,
                )
            )
        self.assertFalse(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )
        challenge = LoginEmailRecoveryChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.attempts, 5)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_recovery_reissue_invalidates_the_previous_code(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        first = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.11"
        )

        replacement = issue_login_email_recovery_code(
            reviewer, change.pk, client_ip="192.0.2.11"
        )

        self.assertNotEqual(first.challenge_id, replacement.challenge_id)
        self.assertFalse(
            verify_login_email_recovery(
                reviewer, change.pk, first.challenge_id, first.code
            )
        )
        self.assertTrue(
            verify_login_email_recovery(
                reviewer, change.pk, replacement.challenge_id, replacement.code
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "recovered@example.test")

    def test_recovery_rejects_malformed_codes_wrong_sessions_and_stale_status(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.12"
        )

        self.assertFalse(
            verify_login_email_recovery(reviewer, change.pk, "not-a-uuid", issued.code)
        )
        for malformed_code in (
            "",
            " 12345",
            "\uff11\uff12\uff13\uff14\uff15\uff16",
            "123456\n",
        ):
            with self.subTest(code=malformed_code):
                self.assertFalse(
                    verify_login_email_recovery(
                        reviewer, change.pk, issued.challenge_id, malformed_code
                    )
                )

        other_session = self.request(self.other_lead)
        self.assertFalse(
            verify_login_email_recovery(
                other_session, change.pk, issued.challenge_id, issued.code
            )
        )
        wrong_host = self.factory.post(
            "/login-email-recovery/", HTTP_HOST="recovery-beta.momentumteam.app"
        )
        wrong_host.session = SessionStore(session_key=reviewer.session.session_key)
        wrong_host.user = self.other_lead
        OrganizationMiddleware(lambda req: None)(wrong_host)
        self.assertFalse(
            verify_login_email_recovery(
                wrong_host, change.pk, issued.challenge_id, issued.code
            )
        )

        change.status = LoginEmailChangeRequest.REJECTED
        change.save(update_fields=["status"])
        self.assertFalse(
            verify_login_email_recovery(
                reviewer, change.pk, issued.challenge_id, issued.code
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_demoted_reviewer_cannot_complete_pending_recovery(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.13"
        )
        UserOrganizationMembership.objects.filter(
            user=self.other_lead, organization=self.alpha
        ).update(is_active=False)

        self.assertFalse(
            verify_login_email_recovery(
                reviewer, change.pk, issued.challenge_id, issued.code
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_self_service_requires_a_fresh_current_address_code(self):
        request = self.request(self.user, bind=True)
        current = issue_challenge(
            request, self.owner.login_email, client_ip="192.0.2.1"
        )
        wrong = "000000" if current.code != "000000" else "111111"

        self.assertIsNone(
            start_self_service_login_email_change(
                request,
                current.challenge_id,
                wrong,
                "new@example.test",
                client_ip="192.0.2.1",
            )
        )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_self_service_rejects_unbound_or_foreign_organization_sessions(self):
        unbound = self.request(self.user)
        with self.assertRaises(PermissionDenied):
            self.make_self_service_recovery(unbound)

        bound = self.request(self.user, bind=True)
        current = issue_challenge(bound, self.owner.login_email, client_ip="192.0.2.1")
        foreign = self.request(self.user, "recovery-beta.momentumteam.app")
        with self.assertRaises(PermissionDenied):
            start_self_service_login_email_change(
                foreign,
                current.challenge_id,
                current.code,
                "new@example.test",
                client_ip="192.0.2.1",
            )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())

    def test_self_service_rejects_same_scope_existing_or_reserved_addresses(self):
        other_user, other_owner = self.make_owner(
            "recovery-other-user", self.alpha, "taken@example.test", verified=True
        )
        reserved_user, reserved_owner = self.make_owner(
            "recovery-reserved-user", self.alpha
        )
        reserve_login_address(
            reserved_owner, kind="personal", email="reserved@example.test"
        )

        for address in (
            "old@example.test",
            "taken@example.test",
            "reserved@example.test",
        ):
            with self.subTest(address=address):
                request = self.request(self.user, bind=True)
                current = issue_challenge(
                    request, self.owner.login_email, client_ip="192.0.2.1"
                )
                with self.assertRaises(ValidationError):
                    start_self_service_login_email_change(
                        request,
                        current.challenge_id,
                        current.code,
                        address,
                        client_ip="192.0.2.1",
                    )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())
        self.assertIsNotNone(other_owner.pk)
        self.assertIsNotNone(reserved_owner.pk)

    def test_self_service_allows_same_address_in_a_different_organization(self):
        _, foreign_owner = self.make_owner(
            "recovery-foreign-owner", self.beta, "shared@example.test", verified=True
        )
        request = self.request(self.user, bind=True)
        issued = self.make_self_service_recovery(request, "shared@example.test")
        with patch("organizations.login_email_recovery.send_otp_email", return_value=1):
            deliver_login_email_recovery_code(request, issued)
        self.assertTrue(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )
        self.owner.refresh_from_db()
        foreign_owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "shared@example.test")
        self.assertEqual(foreign_owner.login_email, "shared@example.test")

    def test_lead_mentor_recovery_requires_independent_scoped_review(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        self.assertEqual(change.status, LoginEmailChangeRequest.PENDING_REVIEW)
        with self.assertRaises(PermissionDenied):
            review_login_email_recovery(
                request,
                change.pk,
                approve=True,
                client_ip="192.0.2.5",
            )

        foreign_request = self.request(
            self.foreign_lead, "recovery-beta.momentumteam.app"
        )
        with self.assertRaises(PermissionDenied):
            request_login_email_recovery(
                foreign_request, self.owner.pk, "recovered@example.test"
            )

        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.2"
        )
        with patch("organizations.login_email_recovery.send_otp_email", return_value=1):
            self.assertEqual(
                deliver_login_email_recovery_code(reviewer, issued),
                issued.challenge_id,
            )
        change.refresh_from_db()
        self.assertEqual(change.status, LoginEmailChangeRequest.PENDING_VERIFICATION)
        self.assertEqual(change.reviewed_by_id, self.other_lead.pk)
        self.assertEqual(issued.recipient, "recovered@example.test")
        self.assertTrue(
            verify_login_email_recovery(
                reviewer,
                change.pk,
                issued.challenge_id,
                issued.code,
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "recovered@example.test")

    def test_lead_mentor_target_requires_platform_review_and_notice_wait(self):
        UserOrganizationMembership.objects.filter(
            user=self.user, organization=self.alpha
        ).update(role="LeadMentor")
        request = self.request(self.lead)
        with patch(
            "organizations.login_email_recovery.send_templated_notification",
            return_value=1,
        ) as send_notice:
            change = request_login_email_recovery(
                request, self.owner.pk, "recovered@example.test"
            )
        self.assertEqual(
            send_notice.call_args.kwargs["recipient_list"], ["old@example.test"]
        )
        self.assertIn(
            "login_address_recovery_notice.html",
            send_notice.call_args.kwargs["template_name"],
        )

        same_org_reviewer = self.request(self.other_lead)
        with self.assertRaises(PermissionDenied):
            review_login_email_recovery(
                same_org_reviewer,
                change.pk,
                approve=True,
                client_ip="192.0.2.9",
            )

        platform_user = get_user_model().objects.create_superuser(
            username="recovery-platform-reviewer"
        )
        platform_request = self.request(platform_user, "momentumteam.app")
        with self.assertRaises(RecoveryWaitingPeriod) as waiting:
            review_login_email_recovery(
                platform_request,
                change.pk,
                approve=True,
                client_ip="192.0.2.10",
            )
        self.assertEqual(waiting.exception.recovery_id, change.pk)
        change.refresh_from_db()
        self.assertEqual(change.status, LoginEmailChangeRequest.PENDING_VERIFICATION)
        self.assertEqual(change.reviewed_by_id, platform_user.pk)

        change.created_at = timezone.now() - timedelta(days=2)
        change.save(update_fields=["created_at"])
        issued = issue_login_email_recovery_code(
            platform_request, change.pk, client_ip="192.0.2.10"
        )
        self.assertEqual(issued.recipient, "recovered@example.test")

    def test_forced_organization_email_policy_applies_to_recovery_address(self):
        update_organization_settings(
            self.alpha,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )

        with self.assertRaises(ValidationError):
            request_login_email_recovery(
                self.request(self.lead),
                self.owner.pk,
                "recovered@example.test",
            )
        with patch(
            "organizations.login_email_recovery.send_templated_notification",
            return_value=1,
        ):
            change = request_login_email_recovery(
                self.request(self.lead),
                self.owner.pk,
                "recovered@dept.school.example",
            )
        self.assertEqual(change.new_email, "recovered@dept.school.example")

    def test_staff_recovery_fails_closed_when_old_address_notice_fails(self):
        with patch(
            "organizations.login_email_recovery.send_templated_notification",
            return_value=0,
        ):
            with self.assertRaises(RecoveryNoticeDeliveryError):
                request_login_email_recovery(
                    self.request(self.lead),
                    self.owner.pk,
                    "recovered@example.test",
                )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())

    def test_staff_recovery_audit_failure_rolls_back_request_before_notice(self):
        with (
            patch("organizations.login_email_recovery.log_event", return_value=None),
            patch(
                "organizations.login_email_recovery.send_templated_notification"
            ) as send_notice,
            self.assertRaisesRegex(RuntimeError, "audit logging failed"),
        ):
            request_login_email_recovery(
                self.request(self.lead),
                self.owner.pk,
                "recovered@example.test",
            )

        self.assertFalse(LoginEmailChangeRequest.objects.exists())
        send_notice.assert_not_called()

    def test_legacy_global_lead_group_does_not_authorize_recovery(self):
        legacy = get_user_model().objects.create_user(username="recovery-legacy-lead")
        group, _ = Group.objects.get_or_create(name="LeadMentor")
        legacy.groups.add(group)
        request = self.request(legacy)

        with self.assertRaises(PermissionDenied):
            request_login_email_recovery(
                request, self.owner.pk, "recovered@example.test"
            )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())

    def test_platform_superusers_handle_platform_accounts_on_root_domain(self):
        platform_user = get_user_model().objects.create_superuser(
            username="recovery-platform-user"
        )
        platform_owner = AccountOwnership.objects.create(
            user=platform_user,
            organization=None,
            login_email="platform-old@example.test",
            login_email_key="platform-old@example.test",
            login_email_verified_at=timezone.now(),
        )
        admin = get_user_model().objects.create_superuser(username="recovery-admin")
        reviewer_user = get_user_model().objects.create_superuser(
            username="recovery-reviewer"
        )
        root = self.request(admin, "momentumteam.app")
        change = request_login_email_recovery(
            root, platform_owner.pk, "platform-new@example.test"
        )
        tenant_root = self.request(admin)
        with self.assertRaises(PermissionDenied):
            request_login_email_recovery(
                tenant_root, platform_owner.pk, "another@example.test"
            )

        review = self.request(reviewer_user, "momentumteam.app")
        issued = review_login_email_recovery(
            review, change.pk, approve=True, client_ip="192.0.2.3"
        )
        self.assertTrue(
            verify_login_email_recovery(
                review,
                change.pk,
                issued.challenge_id,
                issued.code,
            )
        )
        platform_owner.refresh_from_db()
        self.assertEqual(platform_owner.login_email, "platform-new@example.test")

        tenant_user, tenant_owner = self.make_owner(
            "recovery-cross-tenant", self.beta, "tenant-old@example.test", verified=True
        )
        cross_tenant = request_login_email_recovery(
            root, tenant_owner.pk, "tenant-new@example.test"
        )
        cross_tenant_review = self.request(reviewer_user, "momentumteam.app")
        tenant_issued = review_login_email_recovery(
            cross_tenant_review,
            cross_tenant.pk,
            approve=True,
            client_ip="192.0.2.6",
        )
        with patch(
            "organizations.login_email_recovery.send_otp_email", return_value=1
        ) as send_otp_email:
            deliver_login_email_recovery_code(cross_tenant_review, tenant_issued)
        send_otp_email.assert_called_once_with(
            "tenant-new@example.test",
            tenant_issued.code,
            organization=self.beta,
            expires_in="10 minutes",
        )
        self.assertTrue(
            verify_login_email_recovery(
                cross_tenant_review,
                cross_tenant.pk,
                tenant_issued.challenge_id,
                tenant_issued.code,
            )
        )
        tenant_owner.refresh_from_db()
        self.assertEqual(tenant_owner.login_email, "tenant-new@example.test")

    def test_expired_or_stale_recovery_cannot_change_identity(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.4"
        )
        change.refresh_from_db()
        change.expires_at = timezone.now() - timedelta(seconds=1)
        change.save(update_fields=["expires_at"])
        self.assertFalse(
            verify_login_email_recovery(
                reviewer,
                change.pk,
                issued.challenge_id,
                issued.code,
            )
        )
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.login_email, "old@example.test")

    def test_changed_old_identity_expires_pending_recovery(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.7"
        )
        self.owner.login_email = "changed-before-recovery@example.test"
        self.owner.login_email_key = "changed-before-recovery@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])

        self.assertFalse(
            verify_login_email_recovery(
                reviewer,
                change.pk,
                issued.challenge_id,
                issued.code,
            )
        )
        change.refresh_from_db()
        self.owner.refresh_from_db()
        self.assertEqual(change.status, LoginEmailChangeRequest.EXPIRED)
        self.assertEqual(self.owner.login_email, "changed-before-recovery@example.test")

    def test_owner_deletion_removes_recovery_rows_but_preserves_audit_detail(self):
        request = self.request(self.user, bind=True)
        issued = self.make_self_service_recovery(request)
        with patch("organizations.login_email_recovery.send_otp_email", return_value=1):
            deliver_login_email_recovery_code(request, issued)
        self.assertTrue(
            verify_login_email_recovery(
                request,
                issued.recovery_id,
                issued.challenge_id,
                issued.code,
            )
        )

        self.user.delete()

        self.assertFalse(LoginEmailChangeRequest.objects.exists())
        self.assertFalse(LoginEmailRecoveryChallenge.objects.exists())
        audit = AuditLog.objects.get(event=AuditEvent.LOGIN_ADDRESS_REPLACED)
        detail = LoginAddressAuditDetail.objects.get(audit_log=audit)
        self.assertEqual(detail.old_address, "old@example.test")
        self.assertEqual(detail.new_address, "new@example.test")

    def test_deleted_reviewer_invalidates_pending_address_verification(self):
        request = self.request(self.lead)
        change = request_login_email_recovery(
            request, self.owner.pk, "recovered@example.test"
        )
        reviewer = self.request(self.other_lead)
        issued = review_login_email_recovery(
            reviewer, change.pk, approve=True, client_ip="192.0.2.8"
        )
        self.other_lead.delete()

        self.assertFalse(
            verify_login_email_recovery(
                reviewer,
                change.pk,
                issued.challenge_id,
                issued.code,
            )
        )
        change.refresh_from_db()
        self.owner.refresh_from_db()
        self.assertEqual(change.status, LoginEmailChangeRequest.EXPIRED)
        self.assertEqual(self.owner.login_email, "old@example.test")
