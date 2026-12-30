from unittest.mock import patch
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    UserOrganizationMembership,
)
from programs.models import Adult

User = get_user_model()


ROOT_DOMAIN = "example.test"


@override_settings(
    SCOPED_AUTH_ROUTES_ENABLED=True,
    EMAIL_ASYNC=False,
    MOMENTUM_ROOT_DOMAIN=ROOT_DOMAIN,
    ALLOWED_HOSTS=[".example.test", "testserver"],
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class ScopedAuthenticationRouteTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Scoped Login Team",
            slug="scoped-login-team",
            subdomain="scoped-login",
        )
        self.host = f"{self.organization.subdomain}.{ROOT_DOMAIN}"

    def test_password_and_email_management_routes_are_not_available(self):
        blocked_paths = (
            reverse("account_reset_password"),
            reverse("account_change_password"),
            reverse("account_email"),
            reverse("account_signup"),
            "/accounts/password/reset/key/invalid-token/",
            "/accounts/not-a-route/",
        )

        for path in blocked_paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_login_page_only_allows_get(self):
        self.assertEqual(reverse("tenant_login"), "/login/")
        legacy_response = self.client.get(reverse("account_login"), HTTP_HOST=self.host)
        self.assertRedirects(
            legacy_response, reverse("tenant_login"), fetch_redirect_response=False
        )
        self.assertEqual(
            self.client.get(reverse("tenant_login"), HTTP_HOST=self.host).status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/tenant-login/", HTTP_HOST=self.host).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(reverse("account_login"), HTTP_HOST=self.host).status_code,
            404,
        )

    def test_platform_admin_login_uses_scoped_login_and_safe_next(self):
        response = self.client.get(
            "/admin/login/",
            {"next": reverse("admin:index")},
            HTTP_HOST=ROOT_DOMAIN,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("platform_admin:login"))
        login_response = self.client.get(response.url, HTTP_HOST=ROOT_DOMAIN)
        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(login_response.context["next_url"], reverse("admin:index"))

        unsafe_response = self.client.get(
            reverse("platform_admin:login"),
            {"next": "https://attacker.example/"},
            HTTP_HOST=ROOT_DOMAIN,
        )
        self.assertEqual(unsafe_response.status_code, 200)
        self.assertEqual(
            unsafe_response.context["next_url"],
            reverse("platform_admin:dashboard"),
        )

    def test_admin_login_post_is_not_available(self):
        self.assertEqual(
            self.client.post("/admin/login/", HTTP_HOST=ROOT_DOMAIN).status_code, 404
        )

    def test_authenticated_staff_admin_login_goes_to_admin_index(self):
        staff_user = User.objects.create_user(
            username="platform-admin",
            email="platform-admin@example.test",
            is_staff=True,
            is_superuser=True,
        )
        scoped_login(self.client, staff_user, platform=True)

        response = self.client.get("/admin/login/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("admin:index"))

    def test_authenticated_non_superuser_staff_is_sent_to_code_login(self):
        staff_user = User.objects.create_user(
            username="non-superuser-staff",
            email="non-superuser-staff@example.test",
            is_staff=True,
        )
        UserOrganizationMembership.objects.create(
            user=staff_user,
            organization=self.organization,
            role="Staff",
            is_active=True,
        )
        scoped_login(
            self.client,
            staff_user,
            organization=self.organization,
            host=self.host,
        )

        response = self.client.get("/admin/login/", HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 404)

    def test_scoped_code_request_confirmation_and_logout(self):
        profile = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Example",
            last_name="Parent",
            personal_email="parent@example.test",
            is_parent=True,
        )
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send:
            request_response = self.client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "parent@example.test"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.23",
            )
        self.assertTrue(send.called)
        self.assertEqual(request_response.status_code, 302)
        code = send.call_args.args[1]

        confirm_response = self.client.post(
            reverse("tenant_login"),
            {"action": "verify_code", "code": code},
            HTTP_HOST=self.host,
        )
        self.assertRedirects(
            confirm_response,
            reverse("profile_dashboard"),
            fetch_redirect_response=False,
        )
        profile.refresh_from_db()
        self.assertIsNotNone(profile.user_id)
        self.assertEqual(
            str(self.client.session.get("_auth_user_id")), str(profile.user_id)
        )
        self.assertEqual(
            profile.user.account_ownership.organization_id, self.organization.pk
        )
        self.assertIsNotNone(profile.user.account_ownership.login_email_verified_at)

        logout_response = self.client.post(
            reverse("tenant_logout"), HTTP_HOST=self.host
        )
        self.assertRedirects(
            logout_response, reverse("tenant_login"), fetch_redirect_response=False
        )
        self.assertNotIn("_auth_user_id", self.client.session)
