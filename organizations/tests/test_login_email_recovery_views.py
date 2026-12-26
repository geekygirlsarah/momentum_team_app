from datetime import timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog
from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.login_email_recovery_views import PlatformLoginEmailRecoveryView
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    LoginEmailChangeRequest,
    Organization,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import bind_authenticated_session

User = get_user_model()
ROOT_DOMAIN = "momentumteam.app"


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN=ROOT_DOMAIN,
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
    SECURE_SSL_REDIRECT=False,
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
    SESSION_COOKIE_DOMAIN=None,
    CSRF_COOKIE_DOMAIN=None,
)
class LoginEmailRecoveryViewTests(TransactionTestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Recovery Alpha",
            slug="view-recovery-alpha",
            subdomain="view-recovery-alpha",
        )
        self.beta = Organization.objects.create(
            name="Recovery Beta",
            slug="view-recovery-beta",
            subdomain="view-recovery-beta",
        )
        self.self_user, self.self_owner = self.make_owner(
            "self-recovery-user", self.alpha, "self-old@example.test", role="Mentor"
        )
        self.requester, self.requester_owner = self.make_owner(
            "recovery-requester",
            self.alpha,
            "requester@example.test",
            role="LeadMentor",
        )
        self.reviewer, self.reviewer_owner = self.make_owner(
            "recovery-reviewer", self.alpha, "reviewer@example.test", role="LeadMentor"
        )
        self.target, self.target_owner = self.make_owner(
            "recovery-target", self.alpha, "target-old@example.test", role="Mentor"
        )
        self.foreign_target, self.foreign_owner = self.make_owner(
            "foreign-target", self.beta, "foreign-old@example.test", role="Mentor"
        )
        self.platform_user, self.platform_owner = self.make_owner(
            "recovery-platform", None, "platform-old@example.test", platform=True
        )
        self.self_client = self.bound_client(
            self.self_user, f"view-recovery-alpha.{ROOT_DOMAIN}"
        )
        self.requester_client = self.bound_client(
            self.requester, f"view-recovery-alpha.{ROOT_DOMAIN}"
        )
        self.reviewer_client = self.bound_client(
            self.reviewer, f"view-recovery-alpha.{ROOT_DOMAIN}"
        )
        self.platform_client = self.bound_client(self.platform_user, ROOT_DOMAIN)
        self.recovery_url = reverse("tenant_login_email_recovery")

    def make_owner(self, username, organization, email, *, role=None, platform=False):
        if platform:
            user = User.objects.create_superuser(username=username, email="")
        else:
            user = User.objects.create_user(username=username, email="")
        owner = AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=email,
            login_email_key=normalize_login_email(email),
            login_email_verified_at=timezone.now(),
        )
        if organization is not None:
            UserOrganizationMembership.objects.create(
                user=user,
                organization=organization,
                role=role,
                is_active=True,
            )
        return user, owner

    @staticmethod
    def bound_client(user, host):
        client = Client()
        client.force_login(user)
        request = RequestFactory().get("/", HTTP_HOST=host)
        request.session = SessionStore(session_key=client.session.session_key)
        AuthenticationMiddleware(lambda req: None).process_request(request)
        OrganizationMiddleware(lambda req: None)(request)
        bind_authenticated_session(request)
        request.session.save()
        return client

    def post(self, client, url, data, host, *, follow=True):
        return client.post(
            url,
            data,
            HTTP_HOST=host,
            REMOTE_ADDR="192.0.2.41",
            HTTP_CF_CONNECTING_IP="203.0.113.41",
            follow=follow,
        )

    def test_self_service_requires_both_codes_and_logs_out_after_replacement(self):
        host = f"view-recovery-alpha.{ROOT_DOMAIN}"
        with (
            patch(
                "organizations.scoped_login_delivery.send_otp_email", return_value=1
            ) as send_otp_email,
            patch(
                "organizations.login_email_recovery.send_otp_email", return_value=1
            ) as send_recovery_email,
        ):
            current_response = self.post(
                self.self_client,
                self.recovery_url,
                {"action": "request_current_code"},
                host,
            )
            current_code = send_otp_email.call_args.args[1]
            self.assertEqual(current_response.status_code, 200)
            self.assertContains(current_response, "code will be sent")

            start_response = self.post(
                self.self_client,
                self.recovery_url,
                {
                    "action": "start_self_service",
                    "self_service-current_code": current_code,
                    "self_service-new_email": "self-new@example.test",
                },
                host,
            )
            replacement_code = send_recovery_email.call_args.args[1]
            self.assertEqual(start_response.status_code, 200)
            self.assertContains(start_response, "verification code has been sent")

            verify_response = self.post(
                self.self_client,
                self.recovery_url,
                {
                    "action": "verify_self_service",
                    "self_recovery-code": replacement_code,
                },
                host,
                follow=False,
            )

        self.assertEqual(verify_response.status_code, 302)
        self.assertEqual(verify_response.url, reverse("tenant_login"))
        self.assertNotIn(SESSION_KEY, self.self_client.session)
        self.self_owner.refresh_from_db()
        self.assertEqual(self.self_owner.login_email, "self-new@example.test")
        self.assertIsNotNone(self.self_owner.login_email_verified_at)
        self.assertTrue(
            AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_REPLACED).exists()
        )

    def test_recovery_code_request_without_cloudflare_ip_fails_closed(self):
        with patch(
            "organizations.login_email_recovery_views.request_scoped_login_code"
        ) as request_scoped_login_code:
            response = self.self_client.post(
                self.recovery_url,
                {"action": "request_current_code"},
                HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}",
                REMOTE_ADDR="192.0.2.41",
            )

        self.assertEqual(response.status_code, 302)
        request_scoped_login_code.assert_not_called()
        self.assertNotIn("login_recovery_current_challenge", self.self_client.session)

    def test_staff_request_requires_an_independent_reviewer_and_new_address_code(self):
        host = f"view-recovery-alpha.{ROOT_DOMAIN}"
        url = f"{self.recovery_url}?owner_search=recovery-target"
        request_response = self.post(
            self.requester_client,
            url,
            {
                "action": "request_staff_recovery",
                "staff_request-ownership_id": str(self.target_owner.pk),
                "staff_request-new_email": "target-new@example.test",
            },
            host,
        )
        recovery = LoginEmailChangeRequest.objects.get(
            ownership=self.target_owner,
            status=LoginEmailChangeRequest.PENDING_REVIEW,
        )
        self.assertEqual(request_response.status_code, 200)
        self.assertNotContains(request_response, "target-new@example.test")

        requester_review = self.post(
            self.requester_client,
            self.recovery_url,
            {
                "action": "review_staff_recovery",
                "recovery_id": str(recovery.pk),
                "decision": "approve",
            },
            host,
            follow=False,
        )
        recovery.refresh_from_db()
        self.assertEqual(requester_review.status_code, 403)
        self.assertEqual(recovery.status, LoginEmailChangeRequest.PENDING_REVIEW)

        with patch(
            "organizations.login_email_recovery.send_otp_email", return_value=1
        ) as send_otp_email:
            review_response = self.post(
                self.reviewer_client,
                self.recovery_url,
                {
                    "action": "review_staff_recovery",
                    "recovery_id": str(recovery.pk),
                    "decision": "approve",
                },
                host,
            )
            code = send_otp_email.call_args.args[1]
            verify_response = self.post(
                self.reviewer_client,
                self.recovery_url,
                {
                    "action": "verify_staff_recovery",
                    "staff_recovery-code": code,
                },
                host,
            )

        self.assertEqual(review_response.status_code, 200)
        self.assertEqual(verify_response.status_code, 200)
        recovery.refresh_from_db()
        self.target_owner.refresh_from_db()
        self.assertEqual(recovery.status, LoginEmailChangeRequest.COMPLETED)
        self.assertEqual(self.target_owner.login_email, "target-new@example.test")
        self.assertIn(SESSION_KEY, self.reviewer_client.session)

    def test_lead_mentor_target_requires_platform_review_and_notice_wait(self):
        UserOrganizationMembership.objects.filter(
            user=self.target, organization=self.alpha
        ).update(role="LeadMentor")
        host = f"view-recovery-alpha.{ROOT_DOMAIN}"
        with patch(
            "organizations.login_email_recovery.send_templated_notification",
            return_value=1,
        ) as send_notice:
            response = self.post(
                self.requester_client,
                f"{self.recovery_url}?owner_search=recovery-target",
                {
                    "action": "request_staff_recovery",
                    "staff_request-ownership_id": str(self.target_owner.pk),
                    "staff_request-new_email": "target-new@example.test",
                },
                host,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            send_notice.call_args.kwargs["recipient_list"],
            ["target-old@example.test"],
        )
        recovery = LoginEmailChangeRequest.objects.get(
            ownership=self.target_owner,
            status=LoginEmailChangeRequest.PENDING_REVIEW,
        )

        rejected = self.post(
            self.reviewer_client,
            self.recovery_url,
            {
                "action": "review_staff_recovery",
                "recovery_id": str(recovery.pk),
                "decision": "approve",
            },
            host,
            follow=False,
        )
        recovery.refresh_from_db()
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(recovery.status, LoginEmailChangeRequest.PENDING_REVIEW)

        with patch(
            "organizations.login_email_recovery.send_otp_email", return_value=1
        ) as send_otp_email:
            approved = self.post(
                self.platform_client,
                reverse("platform_admin:login_email_recovery"),
                {
                    "action": "review_staff_recovery",
                    "recovery_id": str(recovery.pk),
                    "decision": "approve",
                },
                ROOT_DOMAIN,
            )
        self.assertEqual(approved.status_code, 200)
        self.assertContains(approved, "24-hour notice period")
        self.assertFalse(send_otp_email.called)
        self.assertIn("login_recovery_staff_request_id", self.platform_client.session)
        recovery.refresh_from_db()
        recovery.created_at = timezone.now() - timedelta(days=2)
        recovery.save(update_fields=["created_at"])

        with patch(
            "organizations.login_email_recovery.send_otp_email", return_value=1
        ) as send_otp_email:
            resent = self.post(
                self.platform_client,
                reverse("platform_admin:login_email_recovery"),
                {"action": "resend_staff_recovery"},
                ROOT_DOMAIN,
            )
        self.assertEqual(resent.status_code, 200)
        send_otp_email.assert_called_once()

    def test_tenant_staff_search_and_recovery_cannot_cross_organization(self):
        url = f"{self.recovery_url}?owner_search=foreign-target"
        response = self.post(
            self.requester_client,
            url,
            {
                "action": "request_staff_recovery",
                "staff_request-ownership_id": str(self.foreign_owner.pk),
                "staff_request-new_email": "foreign-new@example.test",
            },
            f"view-recovery-alpha.{ROOT_DOMAIN}",
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "foreign-old@example.test")
        owner_choices = response.context["staff_form"].fields["ownership_id"].choices
        self.assertNotIn(
            str(self.foreign_owner.pk), {str(value) for value, _ in owner_choices}
        )
        self.assertFalse(LoginEmailChangeRequest.objects.exists())

    def test_recovery_requires_a_bound_session_and_routes_are_default_off(self):
        anonymous = Client().get(
            self.recovery_url,
            HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}",
        )
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(anonymous.url, reverse("tenant_login"))

        legacy_client = Client()
        legacy_client.force_login(self.self_user)
        unbound = legacy_client.get(
            self.recovery_url,
            HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}",
        )
        self.assertEqual(unbound.status_code, 403)

        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            disabled = self.self_client.get(
                self.recovery_url,
                HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}",
            )
        self.assertEqual(disabled.status_code, 404)

    def test_platform_recovery_is_root_only_and_uses_platform_scope(self):
        root_url = reverse("platform_admin:login_email_recovery")
        anonymous = Client().get(root_url, HTTP_HOST=ROOT_DOMAIN)
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(anonymous.url, reverse("platform_admin:login"))

        root_response = self.platform_client.get(root_url, HTTP_HOST=ROOT_DOMAIN)
        self.assertEqual(root_response.status_code, 200)
        self.assertContains(root_response, "Staff-assisted recovery request")

        replayed = Client()
        replayed.cookies[settings.SESSION_COOKIE_NAME] = self.platform_client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        tenant_response = replayed.get(
            root_url, HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}"
        )
        self.assertEqual(tenant_response.status_code, 403)

        request = RequestFactory().get(
            root_url, HTTP_HOST=f"view-recovery-alpha.{ROOT_DOMAIN}"
        )
        request.user = self.platform_user
        request.session = SessionStore()
        OrganizationMiddleware(lambda req: None)(request)
        direct_response = PlatformLoginEmailRecoveryView.as_view()(request)
        self.assertEqual(direct_response.status_code, 404)
