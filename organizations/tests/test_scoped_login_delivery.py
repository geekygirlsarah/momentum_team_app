import re
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.transaction import TransactionManagementError
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.models import (
    AccountOwnership,
    LoginIssueRateLimit,
    Organization,
    OrganizationEmailDomain,
    OrganizationSettings,
    ScopedLoginChallenge,
    UserOrganizationMembership,
)
from organizations.scoped_login_delivery import (
    LoginCodeDeliveryError,
    request_scoped_login_code,
)
from organizations.scoped_login_session import complete_scoped_login
from programs.models import Adult, EmailHistory


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class ScopedLoginDeliveryTests(TransactionTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", slug="delivery-alpha", subdomain="delivery-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="delivery-beta", subdomain="delivery-beta"
        )
        operator = get_user_model().objects.create_superuser(
            username="delivery-operator", email="operator@example.test"
        )
        self.domain = OrganizationEmailDomain.objects.create(
            organization=self.alpha,
            hostname="example.test",
            status=OrganizationEmailDomain.STATUS_APPROVED,
            approved_by=operator,
            approved_at=timezone.now(),
        )
        for username, org, address in (
            ("delivery-alpha", self.alpha, "Same@example.test"),
            ("delivery-beta", self.beta, "same@example.test"),
        ):
            user = get_user_model().objects.create_user(
                username=username, email="legacy@example.test"
            )
            AccountOwnership.objects.create(
                user=user,
                organization=org,
                login_email=address,
                login_email_key="same@example.test",
            )
            membership = UserOrganizationMembership.objects.create(
                user=user, organization=org, role="Mentor"
            )
            if org == self.alpha:
                self.user = user
                self.membership = membership
        OrganizationSettings.objects.create(
            organization=self.alpha,
            data={
                "email_settings": {
                    "sender_display_name": "Alpha Sender",
                    "notification_from_email": "alpha@example.test",
                    "organization_name": "Alpha Branding",
                }
            },
        )
        Adult.objects.create(
            organization=self.alpha,
            user=self.user,
            legal_first_name="Test",
            last_name="Person",
            personal_email="contact@example.test",
        )
        self.session = SessionStore()
        self.session.create()

    def request(self, host="delivery-alpha.momentumteam.app"):
        request = self.factory.post("/login/", HTTP_HOST=host)
        request.session = self.session
        request.user = AnonymousUser()
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def delivered_code(self):
        match = re.search(r"Your login code is:\s+([0-9]{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_outer_transaction_is_rejected_before_challenge_or_mail(self):
        request = self.request()
        with transaction.atomic():
            with self.assertRaises(TransactionManagementError):
                request_scoped_login_code(
                    request, "same@example.test", client_ip="192.0.2.1"
                )
        self.assertFalse(ScopedLoginChallenge.objects.exists())
        self.assertFalse(LoginIssueRateLimit.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_disabled_autocommit_is_rejected_before_any_side_effect(self):
        request = self.request()
        connection.set_autocommit(False)
        try:
            with self.assertRaises(TransactionManagementError):
                request_scoped_login_code(
                    request, "same@example.test", client_ip="192.0.2.1"
                )
        finally:
            connection.rollback()
            connection.set_autocommit(True)
        self.assertFalse(ScopedLoginChallenge.objects.exists())
        self.assertFalse(LoginIssueRateLimit.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_email_keeps_ip_counter_after_validation_failure(self):
        with self.assertRaises(ValidationError):
            request_scoped_login_code(self.request(), "invalid", client_ip="192.0.2.1")
        connection.close()
        self.assertEqual(LoginIssueRateLimit.objects.get().count, 1)
        self.assertFalse(ScopedLoginChallenge.objects.exists())

    def test_delivery_uses_scoped_login_address_and_metadata_only_history(self):
        with self.assertNoLogs("organizations.scoped_login_delivery", level="WARNING"):
            challenge_id = request_scoped_login_code(
                self.request(), "same@example.test", client_ip="192.0.2.1"
            )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["Same@example.test"])
        self.assertEqual(
            mail.outbox[0].from_email, '"Alpha Sender" <alpha@example.test>'
        )
        self.assertIn("Alpha Branding", mail.outbox[0].body)
        self.assertIn("10 minutes", mail.outbox[0].body)
        self.assertIn("10 minutes", mail.outbox[0].alternatives[0].content)
        record = EmailHistory.objects.get(
            organization=self.alpha, batch__category="otp"
        )
        self.assertFalse(record.body_retained)
        self.assertIsNone(record.subject)
        self.assertIsNone(record.body_text)
        self.assertIsNone(record.body_html)
        self.assertEqual(record.status, EmailHistory.STATUS_ACCEPTED)
        self.assertTrue(ScopedLoginChallenge.objects.filter(pk=challenge_id).exists())
        self.assertTrue(
            complete_scoped_login(self.request(), challenge_id, self.delivered_code())
        )

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.console.EmailBackend",
                "OPTIONS": {},
            }
        }
    )
    def test_console_backend_outputs_a_usable_login_code(self):
        output = StringIO()
        with patch("sys.stdout", output):
            challenge_id = request_scoped_login_code(
                self.request(), "same@example.test", client_ip="192.0.2.1"
            )
        match = re.search(r"Your login code is:\s+([0-9]{6})\b", output.getvalue())
        self.assertIsNotNone(match)
        self.assertTrue(
            complete_scoped_login(self.request(), challenge_id, match.group(1))
        )

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "GoSAdminPortal.mail_backends.ToSendEmailBackend",
                "OPTIONS": {"api_key": "test-key"},
            }
        }
    )
    @patch("GoSAdminPortal.mail_backends.requests.post")
    def test_tosend_backend_submits_a_usable_login_code(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"message_id": "test-message"}
        challenge_id = request_scoped_login_code(
            self.request(), "same@example.test", client_ip="192.0.2.1"
        )
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["to"], [{"email": "Same@example.test"}])
        match = re.search(r"Your login code is:\s+([0-9]{6})\b", payload["text"])
        self.assertIsNotNone(match)
        self.assertTrue(
            complete_scoped_login(self.request(), challenge_id, match.group(1))
        )

    def test_delivery_is_scoped_to_other_organization(self):
        request_scoped_login_code(
            self.request("delivery-beta.momentumteam.app"),
            "same@example.test",
            client_ip="192.0.2.1",
        )
        self.assertEqual(mail.outbox[0].to, ["same@example.test"])
        self.assertIn("Beta", mail.outbox[0].body)
        self.assertNotIn("Alpha Branding", mail.outbox[0].body)
        self.assertTrue(EmailHistory.objects.filter(organization=self.beta).exists())
        self.assertFalse(EmailHistory.objects.filter(organization=self.alpha).exists())

    @override_settings(
        DEFAULT_FROM_NAME="Platform Sender",
        NOTIFICATION_FROM_EMAIL="platform@example.test",
    )
    def test_platform_delivery_uses_platform_identity_and_no_tenant_history(self):
        admin = get_user_model().objects.create_superuser(username="delivery-admin")
        AccountOwnership.objects.create(
            user=admin,
            login_email="SAME@example.test",
            login_email_key="same@example.test",
        )
        request = self.request("momentumteam.app")
        challenge_id = request_scoped_login_code(
            request, "same@example.test", client_ip="192.0.2.1"
        )
        self.assertEqual(mail.outbox[0].to, ["SAME@example.test"])
        self.assertEqual(
            mail.outbox[0].from_email, '"Platform Sender" <platform@example.test>'
        )
        self.assertIn("Momentum", mail.outbox[0].body)
        self.assertNotIn("Alpha Branding", mail.outbox[0].body)
        self.assertFalse(EmailHistory.objects.exists())
        self.assertTrue(
            complete_scoped_login(request, challenge_id, self.delivered_code())
        )

    def test_delivered_code_cannot_be_used_on_other_host_or_session(self):
        challenge_id = request_scoped_login_code(
            self.request(), "same@example.test", client_ip="192.0.2.1"
        )
        code = self.delivered_code()
        self.assertFalse(
            complete_scoped_login(
                self.request("delivery-beta.momentumteam.app"), challenge_id, code
            )
        )
        another_session = self.request()
        another_session.session = SessionStore()
        another_session.session.create()
        self.assertFalse(complete_scoped_login(another_session, challenge_id, code))
        self.assertTrue(complete_scoped_login(self.request(), challenge_id, code))

    def test_delivered_code_cannot_be_used_after_membership_revocation(self):
        challenge_id = request_scoped_login_code(
            self.request(), "same@example.test", client_ip="192.0.2.1"
        )
        self.membership.is_active = False
        self.membership.save(update_fields=["is_active"])
        self.assertFalse(
            complete_scoped_login(self.request(), challenge_id, self.delivered_code())
        )

    def test_unknown_account_creates_challenge_without_sending(self):
        known_id = request_scoped_login_code(
            self.request(), "same@example.test", client_ip="192.0.2.1"
        )
        mail.outbox.clear()
        challenge_id = request_scoped_login_code(
            self.request(), "missing@example.test", client_ip="192.0.2.1"
        )
        self.assertIs(type(challenge_id), type(known_id))
        self.assertEqual(len(mail.outbox), 0)
        self.assertIsNone(
            ScopedLoginChallenge.objects.get(pk=challenge_id).ownership_id
        )

    def test_user_and_profile_addresses_are_not_login_fallbacks(self):
        for address in ("legacy@example.test", "contact@example.test"):
            challenge_id = request_scoped_login_code(
                self.request(), address, client_ip="192.0.2.1"
            )
            self.assertIsNone(
                ScopedLoginChallenge.objects.get(pk=challenge_id).ownership_id
            )
        self.assertEqual(len(mail.outbox), 0)

    def test_send_failure_consumes_challenge_and_reports_sanitized_error(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email",
            side_effect=RuntimeError("secret code and recipient"),
        ):
            with self.assertLogs(
                "organizations.scoped_login_delivery", level="ERROR"
            ) as logs:
                with self.assertRaises(LoginCodeDeliveryError) as error:
                    request_scoped_login_code(
                        self.request(), "same@example.test", client_ip="192.0.2.1"
                    )
        self.assertNotIn("secret code and recipient", str(error.exception))
        self.assertNotIn("secret code and recipient", " ".join(logs.output))
        connection.close()
        self.assertIsNotNone(ScopedLoginChallenge.objects.get().consumed_at)
        self.assertEqual(
            list(LoginIssueRateLimit.objects.values_list("count", flat=True)), [1, 1]
        )

    def test_zero_sent_is_failure_not_success(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=0
        ):
            with self.assertLogs("organizations.scoped_login_delivery", level="ERROR"):
                with self.assertRaises(LoginCodeDeliveryError):
                    request_scoped_login_code(
                        self.request(), "same@example.test", client_ip="192.0.2.1"
                    )
        self.assertIsNotNone(ScopedLoginChallenge.objects.get().consumed_at)

    def test_unapproved_sender_invalidates_login_challenge_without_sending(self):
        self.domain.status = OrganizationEmailDomain.STATUS_DISABLED
        self.domain.save(update_fields=["status"])
        with self.assertLogs("organizations.scoped_login_delivery", level="ERROR"):
            with self.assertRaises(LoginCodeDeliveryError):
                request_scoped_login_code(
                    self.request(), "same@example.test", client_ip="192.0.2.1"
                )
        self.assertIsNotNone(ScopedLoginChallenge.objects.get().consumed_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_backend_zero_sent_marks_history_unknown(self):
        with patch("django.core.mail.EmailMultiAlternatives.send", return_value=0):
            with self.assertLogs("organizations.scoped_login_delivery", level="ERROR"):
                with self.assertRaises(LoginCodeDeliveryError):
                    request_scoped_login_code(
                        self.request(), "same@example.test", client_ip="192.0.2.1"
                    )
        self.assertIsNotNone(ScopedLoginChallenge.objects.get().consumed_at)
        record = EmailHistory.objects.get(organization=self.alpha)
        self.assertEqual(record.status, EmailHistory.STATUS_UNKNOWN)
        self.assertFalse(record.body_retained)

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "GoSAdminPortal.mail_backends.RedirectEmailBackend",
                "OPTIONS": {
                    "redirect_to": "safe@example.test",
                    "backend": "django.core.mail.backends.locmem.EmailBackend",
                },
            }
        }
    )
    def test_delivery_respects_configured_redirect(self):
        request_scoped_login_code(
            self.request(), "same@example.test", client_ip="192.0.2.1"
        )
        self.assertEqual(mail.outbox[0].to, ["safe@example.test"])
        self.assertEqual(
            mail.outbox[0].extra_headers["X-Original-To"], "Same@example.test"
        )

    def test_backend_exception_invalidates_even_if_message_was_exposed(self):
        exposed = []

        def fail_after_exposing(message, *args, **kwargs):
            exposed.append(
                re.search(r"Your login code is:\s+([0-9]{6})", message.body).group(1)
            )
            raise RuntimeError("sensitive backend details")

        with patch(
            "django.core.mail.EmailMultiAlternatives.send",
            autospec=True,
            side_effect=fail_after_exposing,
        ):
            with self.assertLogs(
                "organizations.scoped_login_delivery", level="ERROR"
            ) as logs:
                with self.assertRaises(LoginCodeDeliveryError):
                    request_scoped_login_code(
                        self.request(), "same@example.test", client_ip="192.0.2.1"
                    )
        self.assertNotIn(exposed[0], " ".join(logs.output))
        self.assertNotIn("Same@example.test", " ".join(logs.output))
        challenge = ScopedLoginChallenge.objects.get()
        self.assertFalse(
            complete_scoped_login(self.request(), challenge.pk, exposed[0])
        )
        record = EmailHistory.objects.get(organization=self.alpha)
        self.assertEqual(record.status, EmailHistory.STATUS_UNKNOWN)
        self.assertIsNone(record.body_text)
        self.assertIsNone(record.body_html)
