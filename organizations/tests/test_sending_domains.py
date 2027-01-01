from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.core.mail import EmailMessage
from django.test import TestCase, override_settings
from django.utils import timezone

from applications.services import _from_email, _send_html_email
from guest_forms.services import _send_html_email as send_guest_email
from momentum.adapter import AccountAdapter
from organizations.models import (
    Organization,
    OrganizationEmailDomain,
    OrganizationSettings,
)
from organizations.sending_domains import (
    UnapprovedSenderError,
    is_approved_sender,
    require_approved_sender,
)
from programs.models import EmailHistory
from programs.utils.email_async import _dispatch_worker
from programs.utils.email_history import queue_email_history, send_messages_with_history
from programs.utils.notifications import (
    _mark_delivery_tracking,
    get_sender_connection,
    send_otp_email,
    send_templated_notification,
)


@override_settings(
    NOTIFICATION_FROM_EMAIL='"Platform" <notify@platform.test>',
    DEFAULT_FROM_EMAIL="fallback@platform.test",
    DEFAULT_FROM_NAME="Platform",
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    TESTING=True,
)
class SendingDomainTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Alpha", subdomain="sender-alpha")
        self.other = Organization.objects.create(name="Beta", subdomain="sender-beta")
        self.operator = User.objects.create_superuser(
            username="operator", email="operator@example.test"
        )
        self.config = OrganizationSettings.objects.create(
            organization=self.org,
            data={"email_settings": {"notification_from_email": "sender@alpha.test"}},
        )
        self.domain = OrganizationEmailDomain.objects.create(
            organization=self.org, hostname="alpha.test"
        )

    def approve(self, domain=None):
        domain = domain or self.domain
        domain.status = OrganizationEmailDomain.STATUS_APPROVED
        domain.approved_by = self.operator
        domain.approved_at = timezone.now()
        domain.save(update_fields=["status", "approved_by", "approved_at"])

    def test_exact_approved_domain_and_lifecycle(self):
        self.assertFalse(is_approved_sender(self.org, "sender@alpha.test"))
        self.approve()
        self.assertTrue(is_approved_sender(self.org, '"Name" <sender@ALPHA.TEST>'))
        for address in ("sender@sub.alpha.test", "sender@notalpha.test"):
            self.assertFalse(is_approved_sender(self.org, address))
        self.assertFalse(is_approved_sender(self.other, "sender@alpha.test"))
        self.domain.status = OrganizationEmailDomain.STATUS_DISABLED
        self.domain.save(update_fields=["status"])
        with self.assertRaises(UnapprovedSenderError):
            require_approved_sender(self.org, "sender@alpha.test")

    def test_platform_defaults_are_exact_addresses_and_format_parsed(self):
        for address in (
            '"Another name" <notify@PLATFORM.TEST>',
            "fallback@platform.test",
        ):
            self.assertTrue(is_approved_sender(self.org, address))
        for address in (
            "other@platform.test",
            "notify@platform.test, other@alpha.test",
            "notify@platform.test\nBcc: other@alpha.test",
        ):
            self.assertFalse(is_approved_sender(self.org, address))
        self.assertEqual(require_approved_sender(None, "anything"), "anything")

    @mock.patch(
        "programs.utils.email_history.send_messages_with_history", return_value=1
    )
    def test_otp_and_templated_default_and_explicit(self, send):
        with self.assertRaises(UnapprovedSenderError):
            send_otp_email("recipient@example.test", "123456", self.org)
        with self.assertRaises(UnapprovedSenderError):
            send_templated_notification(
                "Subject",
                "programs/emails/delivery_issue_alert.html",
                {},
                ["recipient@example.test"],
                organization=self.org,
            )
        self.approve()
        send_otp_email("recipient@example.test", "123456", self.org)
        send_templated_notification(
            "Subject",
            "programs/emails/delivery_issue_alert.html",
            {},
            ["recipient@example.test"],
            organization=self.org,
        )
        with self.assertRaises(UnapprovedSenderError):
            send_templated_notification(
                "Subject",
                "programs/emails/delivery_issue_alert.html",
                {},
                ["recipient@example.test"],
                from_email="sender@foreign.test",
                organization=self.org,
            )
        self.assertEqual(send.call_count, 2)

    def test_sender_connection_and_application_sender(self):
        with self.assertRaises(UnapprovedSenderError):
            get_sender_connection("DEFAULT", organization=self.org)
        with self.assertRaises(UnapprovedSenderError):
            _from_email(self.org)
        self.approve()
        self.assertIn(
            "sender@alpha.test", get_sender_connection("DEFAULT", self.org)[1]
        )
        self.assertIn("sender@alpha.test", _from_email(self.org))
        self.config.data["email_settings"]["sender_accounts"] = [
            {"key": "other", "email": "sender@foreign.test"}
        ]
        self.config.save()
        with self.assertRaises(UnapprovedSenderError):
            get_sender_connection("other", self.org, for_messaging=True)

    @mock.patch("guest_forms.services._should_send_async", return_value=False)
    @mock.patch("guest_forms.services.send_messages_with_history")
    def test_guest_sender_uses_only_own_approved_sender_and_reply_to(
        self, send, _async
    ):
        self.config.data["email_settings"]["reply_to_email"] = "reply@alpha.test"
        self.config.save()
        with self.assertLogs("guest_forms.services", level="ERROR"):
            send_guest_email("Subject", "Body", None, ["to@example.test"], self.org)
        send.assert_not_called()

        self.approve()
        send_guest_email("Subject", "Body", None, ["to@example.test"], self.org)
        message = send.call_args.args[0][0]
        self.assertIn("sender@alpha.test", message.from_email)
        self.assertEqual(message.reply_to, ["reply@alpha.test"])
        self.assertEqual(message._momentum_organization_id, self.org.pk)

        OrganizationSettings.objects.create(
            organization=self.other,
            data={"email_settings": {"notification_from_email": "sender@alpha.test"}},
        )
        send.reset_mock()
        with self.assertLogs("guest_forms.services", level="ERROR"):
            send_guest_email("Subject", "Body", None, ["to@example.test"], self.other)
        send.assert_not_called()

    @mock.patch("guest_forms.services._should_send_async", return_value=False)
    @mock.patch("guest_forms.services.send_messages_with_history")
    def test_guest_automated_sender_falls_back_to_platform_not_named_identity(
        self, send, _async
    ):
        self.config.data["email_settings"] = {
            "sender_accounts": [{"key": "team", "email": "sender@alpha.test"}],
            "reply_to_email": "reply@alpha.test",
        }
        self.config.save()
        send_guest_email("Subject", "Body", None, ["to@example.test"], self.org)
        message = send.call_args.args[0][0]
        self.assertIn("notify@platform.test", message.from_email)
        self.assertEqual(message.reply_to, ["reply@alpha.test"])

    def test_account_email_uses_own_approved_sender(self):
        context = {"code": "123456", "organization": self.org}
        with self.assertRaises(UnapprovedSenderError):
            AccountAdapter().render_mail(
                "account/email/login_code", "to@example.test", context
            )
        self.approve()
        message = AccountAdapter().render_mail(
            "account/email/login_code", "to@example.test", context
        )
        self.assertIn("sender@alpha.test", message.from_email)
        self.assertEqual(message._momentum_organization_id, self.org.pk)

    def test_background_rechecks_revoked_sender_before_backend(self):
        self.approve()
        message = EmailMessage(from_email=_from_email(self.org), to=["to@example.test"])
        _mark_delivery_tracking(message, self.org, history_category="test")
        queue_email_history([message])
        self.domain.status = OrganizationEmailDomain.STATUS_DISABLED
        self.domain.save(update_fields=["status"])
        connection = mock.Mock()
        completed = mock.Mock()
        self.assertEqual(
            _dispatch_worker(
                [message], connection, completed, manage_connections=False
            ),
            0,
        )
        connection.send_messages.assert_not_called()
        self.assertIsInstance(completed.call_args.args[1], UnapprovedSenderError)
        history = EmailHistory.objects.get(organization=self.org)
        self.assertEqual(history.status, EmailHistory.STATUS_FAILED)
        self.assertIsNone(history.attempted_at)

    def test_synchronous_preflight_failure_does_not_mark_delivery_attempted(self):
        message = EmailMessage(from_email="sender@alpha.test", to=["to@example.test"])
        _mark_delivery_tracking(message, self.org, history_category="test")
        with mock.patch.object(message, "send") as send:
            with self.assertRaises(UnapprovedSenderError):
                send_messages_with_history([message])
        send.assert_not_called()
        history = EmailHistory.objects.get(organization=self.org)
        self.assertEqual(history.status, EmailHistory.STATUS_FAILED)
        self.assertIsNone(history.attempted_at)

    def test_synchronous_failure_records_unsent_messages_as_failed(self):
        messages = [
            EmailMessage(from_email="notify@platform.test", to=["to@example.test"])
            for _ in range(2)
        ]
        for message in messages:
            _mark_delivery_tracking(message, self.org, history_category="test")
        with mock.patch.object(messages[0], "send", side_effect=RuntimeError):
            with mock.patch.object(messages[1], "send") as second_send:
                with self.assertRaises(RuntimeError):
                    send_messages_with_history(messages)
        second_send.assert_not_called()
        first, second = EmailHistory.objects.filter(organization=self.org).order_by(
            "pk"
        )
        self.assertEqual(first.status, EmailHistory.STATUS_UNKNOWN)
        self.assertIsNotNone(first.attempted_at)
        self.assertEqual(second.status, EmailHistory.STATUS_FAILED)
        self.assertIsNone(second.attempted_at)

    @mock.patch("applications.services._should_send_async", return_value=False)
    @mock.patch("programs.utils.email_history.send_messages_with_history")
    def test_application_sender_denied_before_delivery(self, send, _async):
        with self.assertRaises(UnapprovedSenderError):
            _send_html_email("Subject", "Body", None, ["to@example.test"], self.org)
        send.assert_not_called()
