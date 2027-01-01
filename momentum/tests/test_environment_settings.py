import json
import os
import runpy
import secrets
from pathlib import Path
from unittest.mock import patch

from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase


class ProductionEnvironmentSettingsTests(SimpleTestCase):
    def load_settings(self, **overrides):
        environment = {
            "DEBUG": "False",
            "SECRET_KEY": secrets.token_urlsafe(32),
            "FILE_ENCRYPTION_KEY": "test-file-key",
            "ALLOWED_HOSTS": "example.test",
            "EMAIL_BACKEND": "tosend",
            "TOSEND_API_KEY": "test-api-key",
        }
        environment.update(overrides)
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("dotenv.load_dotenv"),
            patch("sys.argv", ["manage.py", "runserver"]),
        ):
            return runpy.run_path(
                str(Path(__file__).resolve().parents[1] / "settings.py")
            )

    def test_tosend_does_not_require_smtp_credentials(self):
        config = self.load_settings()
        self.assertEqual(
            config["MAILERS"]["default"]["BACKEND"],
            "momentum.mail_backends.ToSendEmailBackend",
        )

    def test_tosend_requires_its_api_key(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "TOSEND_API_KEY"):
            self.load_settings(TOSEND_API_KEY="")

    def test_smtp_and_redirect_to_smtp_require_credentials(self):
        for overrides in (
            {"EMAIL_BACKEND": "smtp"},
            {"EMAIL_BACKEND": "redirect", "TOSEND_API_KEY": ""},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaisesMessage(ImproperlyConfigured, "EMAIL_HOST_USER"):
                    self.load_settings(**overrides)
                with self.assertRaisesMessage(
                    ImproperlyConfigured, "EMAIL_HOST_PASSWORD"
                ):
                    self.load_settings(EMAIL_HOST_USER="test-user", **overrides)

    def test_redirect_to_tosend_and_disabled_mail_do_not_require_smtp(self):
        redirect = self.load_settings(EMAIL_BACKEND="redirect")
        self.assertEqual(
            redirect["MAILERS"]["default"]["OPTIONS"]["backend"],
            "momentum.mail_backends.ToSendEmailBackend",
        )
        disabled = self.load_settings(EMAILS_ENABLED="False", TOSEND_API_KEY="")
        self.assertEqual(
            disabled["MAILERS"]["default"]["BACKEND"],
            "django.core.mail.backends.dummy.EmailBackend",
        )

    def test_smtp_and_automatic_tosend_resolution(self):
        smtp = self.load_settings(
            EMAIL_BACKEND="smtp",
            EMAIL_HOST_USER="test-user",
            EMAIL_HOST_PASSWORD=secrets.token_urlsafe(32),
            TOSEND_API_KEY="",
        )
        self.assertEqual(
            smtp["MAILERS"]["default"]["BACKEND"],
            "django.core.mail.backends.smtp.EmailBackend",
        )
        automatic = self.load_settings(EMAIL_BACKEND="")
        self.assertEqual(
            automatic["MAILERS"]["default"]["BACKEND"],
            "momentum.mail_backends.ToSendEmailBackend",
        )

    def test_secret_key_fallbacks_accept_json_array_and_verify_old_signature(self):
        old_key = secrets.token_urlsafe(32)
        older_key = secrets.token_urlsafe(32)
        config = self.load_settings(
            SECRET_KEY_FALLBACKS=json.dumps([old_key, older_key]),
            OLD_SECRET_KEY=secrets.token_urlsafe(32),
        )
        self.assertEqual(config["SECRET_KEY_FALLBACKS"], [old_key, older_key])
        old_signature = signing.Signer(key=old_key).sign("message")
        verifier = signing.Signer(
            key=config["SECRET_KEY"], fallback_keys=config["SECRET_KEY_FALLBACKS"]
        )
        self.assertEqual(verifier.unsign(old_signature), "message")

    def test_old_secret_key_is_not_an_implicit_signing_fallback(self):
        config = self.load_settings(OLD_SECRET_KEY=secrets.token_urlsafe(32))
        self.assertEqual(config["SECRET_KEY_FALLBACKS"], [])

    def test_invalid_fallbacks_fail_without_exposing_values(self):
        for value in ("not-json", '["", "private-value"]', '{"secret": "value"}'):
            with self.subTest(value=value):
                with self.assertRaises(ImproperlyConfigured) as error:
                    self.load_settings(SECRET_KEY_FALLBACKS=value)
                self.assertIn("SECRET_KEY_FALLBACKS", str(error.exception))
                self.assertNotIn(value, str(error.exception))

    def test_omitted_or_empty_production_secret_is_rejected(self):
        for invalid_key in ("", "   "):
            with self.subTest(invalid_key=repr(invalid_key)):
                with self.assertRaisesMessage(ImproperlyConfigured, "SECRET_KEY"):
                    self.load_settings(SECRET_KEY=invalid_key)
        with (
            patch.dict(
                os.environ,
                {
                    "DEBUG": "False",
                    "FILE_ENCRYPTION_KEY": "test-file-key",
                    "ALLOWED_HOSTS": "example.test",
                },
                clear=True,
            ),
            patch("dotenv.load_dotenv"),
            self.assertRaisesMessage(ImproperlyConfigured, "SECRET_KEY"),
        ):
            runpy.run_path(str(Path(__file__).resolve().parents[1] / "settings.py"))
