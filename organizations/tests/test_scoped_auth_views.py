from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationInvitation,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import SESSION_BINDING_KEY
from organizations.scoped_auth_views import CHALLENGE_SESSION_KEY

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
)
class ScopedAuthenticationEntryPointTests(TransactionTestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Alpha", slug="auth-alpha", subdomain="auth-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="auth-beta", subdomain="auth-beta"
        )
        self.alpha_user, self.alpha_owner = self.make_owner(
            "scoped-alpha", "shared@example.test", self.alpha
        )
        self.beta_user, self.beta_owner = self.make_owner(
            "scoped-beta", "shared@example.test", self.beta
        )
        self.platform_user, self.platform_owner = self.make_owner(
            "scoped-platform", "platform@example.test", None, platform=True
        )
        self.tenant_client = Client()
        self.other_tenant_client = Client()
        self.platform_client = Client()

    def make_owner(self, username, email, organization, *, platform=False):
        if platform:
            user = User.objects.create_superuser(username=username, email="")
        else:
            user = User.objects.create_user(username=username, email="")
        ownership = AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=email,
            login_email_key=normalize_login_email(email),
        )
        if organization is not None:
            UserOrganizationMembership.objects.create(
                user=user, organization=organization, role="Mentor", is_active=True
            )
        return user, ownership

    def request_code(self, client, url_name, host, email, *, next_url=None):
        data = {"action": "request_code", "email": email}
        if next_url is not None:
            data["next"] = next_url
        return client.post(
            reverse(url_name),
            data,
            HTTP_HOST=host,
            REMOTE_ADDR="192.0.2.20",
            HTTP_CF_CONNECTING_IP="203.0.113.20",
            follow=True,
        )

    def verify_code(self, client, url_name, host, code):
        return client.post(
            reverse(url_name),
            {"action": "verify_code", "code": code},
            HTTP_HOST=host,
            REMOTE_ADDR="192.0.2.20",
        )

    def test_scoped_routes_are_disabled_by_default(self):
        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            tenant_response = self.tenant_client.get(
                reverse("tenant_login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
            )
            platform_response = self.platform_client.get(
                reverse("platform_admin:login"), HTTP_HOST=ROOT_DOMAIN
            )

        self.assertEqual(tenant_response.status_code, 404)
        self.assertEqual(platform_response.status_code, 404)

    def test_tenant_and_platform_auth_cookies_are_host_only(self):
        endpoints = (
            ("tenant_login", f"auth-alpha.{ROOT_DOMAIN}", "shared@example.test"),
            ("platform_admin:login", ROOT_DOMAIN, "platform@example.test"),
        )
        for url_name, host, email in endpoints:
            with self.subTest(host=host):
                client = Client()
                login_page = client.get(reverse(url_name), HTTP_HOST=host)
                csrf_cookie = login_page.cookies[settings.CSRF_COOKIE_NAME]
                self.assertEqual(csrf_cookie["domain"], "")

                with patch(
                    "organizations.scoped_auth_views.request_scoped_login_code",
                    return_value="00000000-0000-0000-0000-000000000001",
                ):
                    response = client.post(
                        reverse(url_name),
                        {"action": "request_code", "email": email},
                        HTTP_HOST=host,
                        REMOTE_ADDR="192.0.2.20",
                        HTTP_CF_CONNECTING_IP="203.0.113.20",
                    )

                self.assertEqual(response.status_code, 302)
                session_cookie = response.cookies[settings.SESSION_COOKIE_NAME]
                self.assertEqual(session_cookie["domain"], "")

    def test_same_email_resolves_only_to_the_host_organization(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            alpha_response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            alpha_code = send_otp_email.call_args.args[1]
            alpha_login = self.verify_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                alpha_code,
            )

            beta_response = self.request_code(
                self.other_tenant_client,
                "tenant_login",
                f"auth-beta.{ROOT_DOMAIN}",
                "shared@example.test",
            )
            beta_code = send_otp_email.call_args.args[1]
            beta_login = self.verify_code(
                self.other_tenant_client,
                "tenant_login",
                f"auth-beta.{ROOT_DOMAIN}",
                beta_code,
            )

        self.assertEqual(alpha_response.status_code, 200)
        self.assertEqual(beta_response.status_code, 200)
        self.assertEqual(alpha_login.status_code, 302)
        self.assertEqual(beta_login.status_code, 302)
        self.assertEqual(alpha_login.wsgi_request.user.pk, self.alpha_user.pk)
        self.assertEqual(beta_login.wsgi_request.user.pk, self.beta_user.pk)
        self.assertEqual(
            alpha_login.wsgi_request.session[SESSION_BINDING_KEY]["organization_id"],
            self.alpha.pk,
        )
        self.assertEqual(
            beta_login.wsgi_request.session[SESSION_BINDING_KEY]["organization_id"],
            self.beta.pk,
        )
        for cookie_name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
            with self.subTest(cookie=cookie_name):
                self.assertEqual(self.tenant_client.cookies[cookie_name]["domain"], "")
        self.alpha_owner.refresh_from_db()
        self.beta_owner.refresh_from_db()
        self.assertIsNotNone(self.alpha_owner.login_email_verified_at)
        self.assertIsNotNone(self.beta_owner.login_email_verified_at)
        self.assertEqual(send_otp_email.call_count, 2)

    def test_platform_login_uses_only_root_platform_ownership(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            response = self.request_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                "platform@example.test",
            )
            code = send_otp_email.call_args.args[1]
            login_response = self.verify_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                code,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(login_response.url, reverse("platform_admin:dashboard"))
        self.assertEqual(login_response.wsgi_request.user.pk, self.platform_user.pk)
        binding = login_response.wsgi_request.session[SESSION_BINDING_KEY]
        self.assertIsNone(binding["organization_id"])

        tenant_host_response = self.platform_client.get(
            reverse("platform_admin:login"), HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )
        self.assertEqual(tenant_host_response.status_code, 404)

    def test_unknown_and_cross_scope_emails_get_the_same_generic_response(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            tenant_unknown = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "platform@example.test",
            )
            platform_unknown = self.request_code(
                self.platform_client,
                "platform_admin:login",
                ROOT_DOMAIN,
                "shared@example.test",
            )

        self.assertEqual(tenant_unknown.status_code, 200)
        self.assertEqual(platform_unknown.status_code, 200)
        self.assertContains(tenant_unknown, "If an eligible account exists")
        self.assertContains(platform_unknown, "If an eligible account exists")
        self.assertEqual(send_otp_email.call_count, 0)
        self.assertTrue(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))
        self.assertTrue(self.platform_client.session.get(CHALLENGE_SESSION_KEY))

    def test_delivery_failure_keeps_the_public_response_generic(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email",
            side_effect=RuntimeError("mail failure for shared@example.test"),
        ):
            response = self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "If an eligible account exists")
        self.assertNotContains(response, "shared@example.test")
        self.assertNotContains(response, "mail failure")
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))

    def test_external_next_is_rejected_and_invalid_code_does_not_authenticate(self):
        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
                next_url="https://attacker.example/",
            )
            code = send_otp_email.call_args.args[1]

        wrong_code = "000000" if code != "000000" else "111111"
        failed = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            wrong_code,
        )
        self.assertEqual(failed.status_code, 302)
        self.assertNotIn(SESSION_KEY, self.tenant_client.session)

        success = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            code,
        )
        self.assertEqual(success.status_code, 302)
        self.assertEqual(success.url, reverse("profile_dashboard"))

    def test_invitation_continuation_survives_scoped_code_login(self):
        invitation = OrganizationInvitation.objects.create(
            organization=self.alpha,
            email="shared@example.test",
            role="LeadMentor",
        )
        invitation_path = reverse(
            "organizations:accept_invitation", args=[invitation.token]
        )
        invitation_response = self.tenant_client.get(
            f"{invitation_path}?source=mail",
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )
        continuation = parse_qs(urlsplit(invitation_response.url).query)["next"][0]

        with patch(
            "organizations.scoped_login_delivery.send_otp_email", return_value=1
        ) as send_otp_email:
            self.request_code(
                self.tenant_client,
                "tenant_login",
                f"auth-alpha.{ROOT_DOMAIN}",
                "shared@example.test",
                next_url=continuation,
            )
            code = send_otp_email.call_args.args[1]
        login_response = self.verify_code(
            self.tenant_client,
            "tenant_login",
            f"auth-alpha.{ROOT_DOMAIN}",
            code,
        )
        accept_response = self.tenant_client.post(
            invitation_path, HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}"
        )

        self.assertEqual(login_response.url, continuation)
        self.assertEqual(accept_response.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, OrganizationInvitation.STATUS_ACCEPTED)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.alpha_user,
                organization=self.alpha,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )

    def test_logout_post_ends_unbound_legacy_session(self):
        self.tenant_client.force_login(self.alpha_user)
        self.assertIn(SESSION_KEY, self.tenant_client.session)

        response = self.tenant_client.post(
            reverse("tenant_logout"),
            {"next": "https://attacker.example/"},
            HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("tenant_login"))
        self.assertNotIn(SESSION_KEY, self.tenant_client.session)
        self.assertNotIn(SESSION_BINDING_KEY, self.tenant_client.session)

    def test_login_uses_cloudflare_ip_and_ignores_forwarded_headers(self):
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code",
            return_value="00000000-0000-0000-0000-000000000001",
        ) as request_scoped_login_code:
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
                REMOTE_ADDR="192.0.2.20",
                HTTP_CF_CONNECTING_IP="198.51.100.55",
                HTTP_X_FORWARDED_FOR="203.0.113.99",
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse("tenant_login"))
        self.assertEqual(
            request_scoped_login_code.call_args.kwargs["client_ip"], "198.51.100.55"
        )

    def test_login_without_cloudflare_ip_fails_closed_before_challenge(self):
        with patch(
            "organizations.scoped_auth_views.request_scoped_login_code"
        ) as request_scoped_login_code:
            response = self.tenant_client.post(
                reverse("tenant_login"),
                {"action": "request_code", "email": "shared@example.test"},
                HTTP_HOST=f"auth-alpha.{ROOT_DOMAIN}",
                REMOTE_ADDR="192.0.2.20",
            )

        self.assertEqual(response.status_code, 200)
        request_scoped_login_code.assert_not_called()
        self.assertFalse(self.tenant_client.session.get(CHALLENGE_SESSION_KEY))
