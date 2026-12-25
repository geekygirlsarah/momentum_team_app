import re
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

User = get_user_model()


@override_settings(SCOPED_AUTH_ROUTES_ENABLED=False, EMAIL_ASYNC=False)
class LegacyAuthenticationLockdownTests(TestCase):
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
        self.assertEqual(self.client.get(reverse("account_login")).status_code, 200)
        self.assertEqual(self.client.post(reverse("account_login")).status_code, 404)

    def test_admin_login_redirects_to_code_login_with_safe_next(self):
        response = self.client.get("/admin/login/", {"next": "/programs/"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("account_login"))
        self.assertEqual(
            parse_qs(urlsplit(response.url).query).get("next"), ["/programs/"]
        )

        unsafe_response = self.client.get(
            "/admin/login/", {"next": "https://attacker.example/"}
        )
        self.assertEqual(unsafe_response.status_code, 302)
        self.assertEqual(urlsplit(unsafe_response.url).path, reverse("account_login"))
        self.assertNotIn("next", parse_qs(urlsplit(unsafe_response.url).query))

    def test_admin_login_post_is_not_available(self):
        self.assertEqual(self.client.post("/admin/login/").status_code, 404)

    def test_authenticated_staff_admin_login_goes_to_admin_index(self):
        staff_user = User.objects.create_user(
            username="staff-admin",
            email="staff-admin@example.com",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(staff_user)

        response = self.client.get("/admin/login/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("admin:index"))

    def test_authenticated_non_superuser_staff_is_sent_to_code_login(self):
        staff_user = User.objects.create_user(
            username="non-superuser-staff",
            email="non-superuser-staff@example.com",
            is_staff=True,
        )
        self.client.force_login(staff_user)

        response = self.client.get("/admin/login/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("account_login"))

    def test_code_request_confirm_and_logout_remain_available(self):
        user = User.objects.create_user(
            username="code-login-user", email="code-login@example.com"
        )
        EmailAddress.objects.create(
            user=user,
            email="code-login@example.com",
            verified=True,
            primary=True,
        )

        self.assertEqual(self.client.get(reverse("account_login")).status_code, 200)
        mail.outbox.clear()
        request_response = self.client.post(
            reverse("account_request_login_code"), {"email": "code-login@example.com"}
        )
        self.assertNotEqual(request_response.status_code, 404)
        self.assertTrue(mail.outbox)

        code = None
        for message in mail.outbox:
            for body in [message.body] + [item[0] for item in message.alternatives]:
                match = re.search(r"\b(\d{6})\b", body)
                if match:
                    code = match.group(1)
                    break
            if code:
                break
        self.assertIsNotNone(code)

        confirm_response = self.client.post(
            reverse("account_confirm_login_code"), {"code": code}
        )
        self.assertNotEqual(confirm_response.status_code, 404)
        self.assertEqual(str(self.client.session.get("_auth_user_id")), str(user.pk))

        logout_response = self.client.post(reverse("account_logout"))
        self.assertNotEqual(logout_response.status_code, 404)
        self.assertNotIn("_auth_user_id", self.client.session)
