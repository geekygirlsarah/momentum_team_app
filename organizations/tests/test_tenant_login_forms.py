from unittest.mock import patch

from allauth.core import context as allauth_context
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationDomain,
    UserOrganizationMembership,
)
from organizations.tenant_login_forms import (
    TenantLoginForm,
    TenantRequestLoginCodeForm,
)

User = get_user_model()


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "team.example.test", "unknown.example.test"],
    ACCOUNT_LOGIN_METHODS={"email"},
    ACCOUNT_LOGIN_BY_CODE_ENABLED=True,
    ACCOUNT_SIGNUP_FIELDS=["email*"],
    ACCOUNT_PREVENT_ENUMERATION=True,
)
class TenantLoginFormsTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", slug="tenant-alpha", subdomain="tenant-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="tenant-beta", subdomain="tenant-beta"
        )
        self.first = self.create_user("alpha-user", self.alpha)
        self.second = self.create_user("beta-user", self.beta)
        self.platform = User.objects.create_superuser(
            username="platform-user", email="shared@example.test"
        )
        AccountOwnership.objects.create(
            user=self.platform,
            organization=None,
            login_email="shared@example.test",
            login_email_key="shared@example.test",
        )
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.alpha,
            hostname="team.example.test",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.platform,
        )

    def create_user(self, username, organization, login_email="shared@example.test"):
        user = User.objects.create_user(username=username, email="shared@example.test")
        AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=login_email,
            login_email_key=login_email.casefold(),
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=organization, role="Mentor"
        )
        return user

    def request(self, host):
        request = self.factory.post("/accounts/login/", HTTP_HOST=host)
        request.session = {}
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def evaluate(self, host, email="shared@example.test", form_class=None):
        request = self.request(host)
        if form_class is TenantLoginForm:
            form = form_class(request=request, data={"login": email})
        else:
            form = TenantRequestLoginCodeForm(data={"email": email})
        with allauth_context.request_context(request):
            valid = form.is_valid()
        self.assertTrue(valid, form.errors)
        return getattr(form, "user", None) if form_class else form._user

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def test_both_otp_forms_resolve_by_validated_host(self, _consume):
        for form_class in (None, TenantLoginForm):
            with self.subTest(form_class=form_class):
                self.assertEqual(
                    self.evaluate(
                        "tenant-alpha.momentumteam.app", form_class=form_class
                    ),
                    self.first,
                )
                self.assertEqual(
                    self.evaluate("team.example.test", form_class=form_class),
                    self.first,
                )
                self.assertEqual(
                    self.evaluate(
                        "tenant-beta.momentumteam.app", form_class=form_class
                    ),
                    self.second,
                )
                self.assertEqual(
                    self.evaluate("momentumteam.app", form_class=form_class),
                    self.platform,
                )
                self.assertIsNone(
                    self.evaluate("unknown.example.test", form_class=form_class)
                )

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def test_unknown_and_revoked_accounts_are_indistinguishable(self, _consume):
        self.assertIsNone(
            self.evaluate("tenant-alpha.momentumteam.app", "missing@example.test")
        )
        UserOrganizationMembership.objects.filter(user=self.first).update(
            is_active=False
        )
        self.assertIsNone(self.evaluate("tenant-alpha.momentumteam.app"))

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def test_inactive_accounts_are_denied_and_profile_email_is_not_identity(
        self, _consume
    ):
        self.first.is_active = False
        self.first.save(update_fields=["is_active"])
        self.assertIsNone(self.evaluate("tenant-alpha.momentumteam.app"))
        self.first.is_active = True
        self.first.save(update_fields=["is_active"])
        self.alpha.is_active = False
        self.alpha.save(update_fields=["is_active"])
        self.assertIsNone(self.evaluate("tenant-alpha.momentumteam.app"))
        self.alpha.is_active = True
        self.alpha.save(update_fields=["is_active"])
        self.create_user(
            "duplicate-alpha", self.alpha, login_email="different@example.test"
        )
        self.assertEqual(self.evaluate("tenant-alpha.momentumteam.app"), self.first)

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def test_missing_host_context_never_selects_an_account(self, _consume):
        request = self.factory.post("/accounts/login/")
        with allauth_context.request_context(request):
            form = TenantRequestLoginCodeForm(data={"email": "shared@example.test"})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertIsNone(form._user)

    @override_settings(ACCOUNT_PREVENT_ENUMERATION=False)
    def test_unknown_email_reports_error_when_enumeration_prevention_is_disabled(self):
        request = self.request("tenant-alpha.momentumteam.app")
        with allauth_context.request_context(request):
            form = TenantRequestLoginCodeForm(data={"email": "missing@example.test"})
            self.assertFalse(form.is_valid())
            self.assertIn("email", form.errors)

    @override_settings(ACCOUNT_SIGNUP_FIELDS=["email*", "password1*", "password2*"])
    def test_password_authentication_cannot_fall_back_to_global_backends(self):
        self.first.set_password("a-test-password")
        self.first.save(update_fields=["password"])
        request = self.request("tenant-alpha.momentumteam.app")
        with allauth_context.request_context(request):
            form = TenantLoginForm(
                request=request,
                data={
                    "login": "shared@example.test",
                    "password": "a-test-password",
                },  # nosec B105
            )
            self.assertFalse(form.is_valid())
            self.assertIsNone(form.user)

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=False)
    def test_rate_limit_is_enforced_for_known_and_unknown_accounts(self, consume):
        request = self.request("tenant-alpha.momentumteam.app")
        for form_class in (TenantRequestLoginCodeForm, TenantLoginForm):
            for email in ("shared@example.test", "missing@example.test"):
                with (
                    self.subTest(email=email, form_class=form_class),
                    allauth_context.request_context(request),
                ):
                    if form_class is TenantLoginForm:
                        form = form_class(request=request, data={"login": email})
                        error_field = "login"
                    else:
                        form = form_class(data={"email": email})
                        error_field = "email"
                    self.assertFalse(form.is_valid())
                    self.assertIn(error_field, form.errors)
        self.assertEqual(consume.call_count, 4)

    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    @override_settings(ACCOUNT_LOGIN_METHODS={"email", "phone"})
    def test_blank_login_and_simultaneous_email_and_phone_are_rejected(self, _consume):
        request = self.request("tenant-alpha.momentumteam.app")
        with allauth_context.request_context(request):
            for value in ("", " \t "):
                with self.subTest(value=value):
                    form = TenantLoginForm(request=request, data={"login": value})
                    form.is_valid()
                    self.assertIsNone(form.user)

            for data in (
                {"email": ""},
                {"email": " \t "},
                {"email": "", "phone": ""},
                {"email": " \t ", "phone": " \t "},
            ):
                with self.subTest(data=data):
                    form = TenantRequestLoginCodeForm(data=data)
                    form.is_valid()
                    self.assertIsNone(getattr(form, "_user", None))

            form = TenantRequestLoginCodeForm(
                data={"email": "shared@example.test", "phone": "+15555550123"}
            )
            self.assertFalse(form.is_valid())
            self.assertIn("phone", form.errors)
