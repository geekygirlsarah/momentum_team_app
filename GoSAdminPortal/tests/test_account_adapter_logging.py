from unittest import mock

from allauth.core.context import request_context
from django.contrib.auth.models import AnonymousUser, User
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.adapter import AccountAdapter
from organizations.models import Organization, OrganizationDomain, OrganizationSettings


class AccountAdapterLoggingTests(TestCase):
    def test_login_code_email_provides_optional_template_fields(self):
        with mock.patch("django.template.base.logger") as template_logger:
            message = AccountAdapter().render_mail(
                "account/email/login_code",
                "student@example.com",
                {"code": "654321"},
            )

        missing_fields = {call.args[1] for call in template_logger.debug.call_args_list}
        self.assertFalse({"application", "subject", "expires_in"} & missing_fields)
        self.assertIn("654321", message.body)

    def test_login_code_email_preserves_optional_template_fields(self):
        message = AccountAdapter().render_mail(
            "account/email/login_code",
            "student@example.com",
            {"code": "654321", "subject": "Custom subject", "expires_in": "5 minutes"},
        )
        self.assertEqual(message.subject, "Custom subject")
        self.assertIn("This code will expire in 5 minutes.", message.body)

    @override_settings(DEBUG=False)
    def test_unknown_account_email_is_suppressed_without_logging(self):
        adapter = AccountAdapter()
        template = "account/email/unknown_account"
        email = "unknown@example.com"
        context = {}

        with mock.patch("GoSAdminPortal.adapter.logger") as logger:
            with (
                mock.patch("GoSAdminPortal.adapter.logging.info") as root_info,
                mock.patch("GoSAdminPortal.adapter.logging.debug") as root_debug,
            ):
                adapter.send_mail(template, email, context)

        logger.assert_not_called()
        root_info.assert_not_called()
        root_debug.assert_not_called()

    @override_settings(
        DEBUG=True,
        EMAIL_ASYNC=False,
        MAILERS={
            "default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}
        },
    )
    def test_login_code_and_recipient_are_not_logged_in_debug_or_staging(self):
        adapter = AccountAdapter()
        template = "account/email/login_code"
        email = "student@example.com"
        context = {"code": "654321"}

        with (
            mock.patch.dict(
                "os.environ",
                {
                    "PRINT_LOGIN_CODE_ALWAYS": "true",
                    "RENDER_EXTERNAL_HOSTNAME": "momentum-staging.example.test",
                },
                clear=False,
            ),
            mock.patch("GoSAdminPortal.adapter.logger") as logger,
            mock.patch("GoSAdminPortal.adapter.logging.info") as root_info,
            mock.patch("GoSAdminPortal.adapter.logging.debug") as root_debug,
        ):
            adapter.send_mail(template, email, context)

        logger.assert_not_called()
        root_info.assert_not_called()
        root_debug.assert_not_called()
        self.assertEqual(mail.outbox[-1].to, [email])
        self.assertIn("654321", mail.outbox[-1].body)

    @override_settings(DEBUG=True, EMAIL_ASYNC=False)
    def test_delivery_errors_do_not_log_recipient_code_or_exception(self):
        adapter = AccountAdapter()
        email = "student@example.com"
        code = "654321"
        failure = RuntimeError(f"refused {email} code={code}")

        with (
            mock.patch(
                "allauth.account.adapter.DefaultAccountAdapter.send_mail",
                side_effect=failure,
            ),
            mock.patch("GoSAdminPortal.adapter.logger") as logger,
        ):
            adapter.send_mail("account/email/login_code", email, {"code": code})

        logger.error.assert_called_once()
        logged = " ".join(str(value) for value in logger.error.call_args.args)
        self.assertNotIn(email, logged)
        self.assertNotIn(code, logged)
        self.assertNotIn(str(failure), logged)


@override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app", EMAIL_ASYNC=False)
class AccountAdapterOrganizationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Robots", slug="robots", subdomain="robots"
        )
        self.other = Organization.objects.create(
            name="Other", slug="other", subdomain="other"
        )
        OrganizationSettings.objects.update_or_create(
            organization=self.org,
            defaults={
                "data": {"email_settings": {"portal_url": "https://wrong.example.org"}}
            },
        )
        self.request = RequestFactory().get(
            "/accounts/login/", HTTP_HOST="other.momentumteam.app"
        )
        self.request.organization = self.org
        self.request.user = AnonymousUser()

    def test_login_email_uses_request_tenant_not_request_host_or_override(self):
        with request_context(self.request):
            AccountAdapter().send_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('href="https://robots.momentumteam.app"', html)
        self.assertNotIn("other.momentumteam.app", html)
        self.assertNotIn("wrong.example.org", html)

    def test_explicit_organization_takes_precedence_for_branding(self):
        with request_context(self.request):
            AccountAdapter().send_mail(
                "account/email/login_code",
                "user@example.com",
                {"code": "123456", "organization": self.other},
            )
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('href="https://other.momentumteam.app"', html)
        self.assertNotIn('href="https://robots.momentumteam.app"', html)

    def test_current_request_takes_precedence_over_stale_adapter_request(self):
        other_request = RequestFactory().get("/accounts/login/")
        other_request.organization = self.other
        with request_context(other_request):
            adapter = AccountAdapter()
        with request_context(self.request):
            adapter.send_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('href="https://robots.momentumteam.app"', html)
        self.assertNotIn("other.momentumteam.app", html)

    def test_direct_render_uses_request_tenant(self):
        with request_context(self.request):
            message = AccountAdapter().render_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        html = message.alternatives[0][0]
        self.assertIn('href="https://robots.momentumteam.app"', html)
        self.assertNotIn("other.momentumteam.app", html)

    def test_login_email_uses_active_domain_and_falls_back_when_disabled(self):
        domain = OrganizationDomain.objects.create(
            organization=self.org,
            hostname="robots.example.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=timezone.now(),
            activated_at=timezone.now(),
            activated_by=User.objects.create_user(username="domain_operator"),
        )
        with request_context(self.request):
            AccountAdapter().send_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        self.assertIn(
            'href="https://robots.example.org"', mail.outbox[-1].alternatives[0][0]
        )
        domain.status = OrganizationDomain.STATUS_DISABLED
        domain.save(update_fields=["status"])
        with request_context(self.request):
            AccountAdapter().send_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        self.assertIn(
            'href="https://robots.momentumteam.app"', mail.outbox[-1].alternatives[0][0]
        )
        self.assertNotIn("robots.example.org", mail.outbox[-1].alternatives[0][0])

    def test_login_email_without_safe_tenant_url_does_not_use_default(self):
        self.org.is_active = False
        self.org.save(update_fields=["is_active"])
        with request_context(self.request):
            AccountAdapter().send_mail(
                "account/email/login_code", "user@example.com", {"code": "123456"}
            )
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("Robots Portal", html)
        self.assertIn('href="https://momentumteam.app/about/"', html)
        self.assertNotIn("gos.momentumteam.app", html)

    @override_settings(
        EMAIL_ASYNC=True,
        MAILERS={
            "default": {"BACKEND": "django.core.mail.backends.dummy.EmailBackend"}
        },
    )
    def test_background_delivery_captures_tenant_before_thread_starts(self):
        adapter = AccountAdapter()
        with mock.patch("GoSAdminPortal.adapter.threading.Thread") as thread:
            with request_context(self.request):
                adapter.send_mail(
                    "account/email/login_code", "user@example.com", {"code": "123456"}
                )
            kwargs = thread.call_args.kwargs
            with (
                override_settings(
                    MAILERS={
                        "default": {
                            "BACKEND": "django.core.mail.backends.locmem.EmailBackend"
                        }
                    }
                ),
                mock.patch("django.db.close_old_connections"),
            ):
                kwargs["target"](**kwargs["kwargs"])
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('href="https://robots.momentumteam.app"', html)
