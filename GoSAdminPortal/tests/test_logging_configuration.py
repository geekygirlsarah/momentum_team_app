import logging
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.template import Context, Template
from django.test import SimpleTestCase, override_settings


class LoggingConfigurationTests(SimpleTestCase):
    def test_template_debug_does_not_expose_context_when_django_debug_logging_enabled(
        self,
    ):
        django_logger = logging.getLogger("django")
        template_logger = logging.getLogger("django.template")
        output = StringIO()
        handler = logging.StreamHandler(output)
        original_level = django_logger.level
        django_logger.setLevel(logging.DEBUG)
        django_logger.addHandler(handler)
        self.addCleanup(django_logger.setLevel, original_level)
        self.addCleanup(django_logger.removeHandler, handler)
        self.addCleanup(handler.close)

        Template("{% if missing %}yes{% endif %}").render(
            Context({"code": "synthetic-secret"})
        )
        template_logger.warning("template warning")

        self.assertIn("template warning", output.getvalue())
        self.assertNotIn("synthetic-secret", output.getvalue())
        self.assertNotIn("Exception while resolving variable", output.getvalue())

    def test_django_records_are_not_emitted_again_by_the_root_logger(self):
        django_config = settings.LOGGING["loggers"]["django"]
        django_logger = logging.getLogger("django")

        self.assertEqual(django_config["handlers"], ["console", "application_errors"])
        self.assertFalse(django_config["propagate"])
        self.assertFalse(django_logger.propagate)
        self.assertEqual(len(django_logger.handlers), 2)

        request_config = settings.LOGGING["loggers"]["django.request"]
        security_config = settings.LOGGING["loggers"]["django.security"]
        self.assertEqual(request_config["handlers"], ["mail_admins", "console"])
        self.assertFalse(request_config["propagate"])
        self.assertEqual(security_config["handlers"], ["mail_admins", "console"])
        self.assertFalse(security_config["propagate"])

        audit_config = settings.LOGGING["loggers"]["audit"]
        expected_audit_handlers = (
            ["audit_null"] if settings.TESTING else ["audit_stdout", "audit_stderr"]
        )
        self.assertEqual(audit_config["handlers"], expected_audit_handlers)
        self.assertEqual(audit_config["propagate"], not settings.TESTING)


@override_settings(DEBUG=False, ADMINS=["admin@example.com"])
class ApplicationErrorAlertTests(SimpleTestCase):
    def setUp(self):
        from GoSAdminPortal.logging_handlers import ApplicationErrorEmailHandler

        self.handler = ApplicationErrorEmailHandler()
        self.logger = logging.getLogger("applications.alert_test")
        self.original_level = self.logger.level
        self.original_propagate = self.logger.propagate
        self.logger.setLevel(logging.ERROR)
        self.logger.propagate = False
        self.logger.addHandler(self.handler)
        self.addCleanup(self.logger.removeHandler, self.handler)
        self.addCleanup(self.logger.setLevel, self.original_level)
        self.addCleanup(setattr, self.logger, "propagate", self.original_propagate)

    @patch("django.core.mail.mail_admins")
    def test_alert_omits_log_message_and_exception_details(self, mail_admins):
        try:
            raise ValueError("private exception value")
        except ValueError:
            self.logger.exception("private log message %s", "private argument")

        subject, body = mail_admins.call_args.args
        self.assertIn("application error", subject.lower())
        self.assertIn("ValueError", body)
        self.assertIn("test_logging_configuration.py", body)
        for secret in ("private log message", "private argument", "private exception"):
            self.assertNotIn(secret, subject + body)

    @patch("django.core.mail.mail_admins")
    def test_repeated_error_is_throttled_but_distinct_error_is_sent(self, mail_admins):
        record = logging.LogRecord(
            "example", logging.ERROR, __file__, 42, "error", (), None
        )
        other = logging.LogRecord(
            "example", logging.ERROR, __file__, 43, "error", (), None
        )
        self.handler.handle(record)
        self.handler.handle(record)
        self.handler.handle(other)
        self.assertEqual(mail_admins.call_count, 2)

    @patch("GoSAdminPortal.logging_handlers.time.monotonic", side_effect=[1, 300, 301])
    @patch("django.core.mail.mail_admins")
    def test_repeated_error_is_sent_again_after_five_minutes(self, mail_admins, clock):
        record = logging.LogRecord(
            "example", logging.ERROR, __file__, 42, "error", (), None
        )
        self.handler.handle(record)
        self.handler.handle(record)
        self.handler.handle(record)
        self.assertEqual(mail_admins.call_count, 2)

    @patch("django.core.mail.mail_admins")
    def test_email_failure_is_logged_without_recursive_alerts_and_can_retry(
        self, mail_admins
    ):
        mail_admins.side_effect = [RuntimeError("private mail failure"), None]
        record = logging.LogRecord(
            "example", logging.ERROR, __file__, 42, "error", (), None
        )
        with self.assertLogs(
            "GoSAdminPortal.logging_handlers", level="ERROR"
        ) as captured:
            self.handler.handle(record)
        self.assertNotIn("private mail failure", " ".join(captured.output))
        self.handler.handle(record)
        self.assertEqual(mail_admins.call_count, 2)

    @override_settings(DEBUG=True)
    @patch("django.core.mail.mail_admins")
    def test_debug_mode_does_not_send_alerts(self, mail_admins):
        self.handler.handle(
            logging.LogRecord("example", logging.ERROR, __file__, 42, "error", (), None)
        )
        mail_admins.assert_not_called()

    @override_settings(ADMINS=[])
    @patch("django.core.mail.mail_admins")
    def test_missing_recipients_do_not_send_alerts(self, mail_admins):
        self.handler.handle(
            logging.LogRecord("example", logging.ERROR, __file__, 42, "error", (), None)
        )
        mail_admins.assert_not_called()

    def test_configured_loggers_send_to_admins_without_duplicate_request_alerts(self):
        for logger_name in (
            "applications.alert_integration",
            "django.alert_integration",
        ):
            logger = logging.getLogger(logger_name)
            original_level = logger.level
            logger.setLevel(logging.ERROR)
            self.addCleanup(logger.setLevel, original_level)
            logger.error("private log detail")

        request_logger = logging.getLogger("django.request")
        request_logger.error("server error")

        self.assertEqual(len(mail.outbox), 3)
        for message in mail.outbox:
            self.assertEqual(message.to, ["admin@example.com"])
            self.assertEqual(message.from_email, settings.SERVER_EMAIL)
        self.assertNotIn("private log detail", mail.outbox[0].body)
        self.assertNotIn("private log detail", mail.outbox[1].body)

    @patch("django.core.mail.mail_admins")
    def test_mail_backend_logging_does_not_reenter_handler(self, mail_admins):
        def send_mail(*args, **kwargs):
            self.logger.error("mail backend failed")

        mail_admins.side_effect = send_mail
        self.logger.error("initial error")
        mail_admins.assert_called_once()
