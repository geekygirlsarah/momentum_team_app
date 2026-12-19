from django.contrib.auth import get_user_model
from django.test import (
    Client,
    RequestFactory,
    SimpleTestCase,
    TestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone

from organizations.login_client_ip import ClientIPError, resolve_login_client_ip


class LoginClientIPTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def resolve(self, client_ip=None, *, remote_addr="192.0.2.1", forwarded=None):
        meta = {"REMOTE_ADDR": remote_addr}
        if client_ip is not None:
            meta["HTTP_CF_CONNECTING_IP"] = client_ip
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        request = self.factory.get("/login/", **meta)
        return resolve_login_client_ip(request)

    def test_cloudflare_header_is_the_only_ip_source(self):
        self.assertEqual(
            self.resolve(
                "203.0.113.7",
                remote_addr="198.51.100.1",
                forwarded="192.0.2.99",
            ),
            "203.0.113.7",
        )

    def test_missing_or_invalid_cloudflare_header_fails_closed(self):
        for value in (None, "", "unknown", "203.0.113.7, 192.0.2.1", "x" * 65):
            with self.subTest(value=value), self.assertRaises(ClientIPError):
                self.resolve(value)

    def test_ipv4_mapped_ipv6_is_canonicalized(self):
        self.assertEqual(self.resolve("::ffff:192.0.2.3"), "192.0.2.3")

    def test_other_ip_headers_and_remote_addr_do_not_fallback(self):
        request = self.factory.get(
            "/login/",
            REMOTE_ADDR="192.0.2.1",
            HTTP_X_FORWARDED_FOR="203.0.113.7",
            HTTP_X_REAL_IP="203.0.113.8",
            HTTP_FORWARDED="for=203.0.113.9",
        )
        with self.assertRaises(ClientIPError):
            resolve_login_client_ip(request)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
)
class IngressIPProbeTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(username="probe-admin")
        self.ordinary_user = get_user_model().objects.create_user(username="probe-user")
        self.client.force_login(self.admin)
        self.url = reverse("platform_admin:ingress_ip_probe")

    def test_probe_is_disabled_by_default(self):
        response = self.client.get(self.url, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 404)

    @override_settings(INGRESS_IP_PROBE_ENABLED=True)
    def test_probe_requires_active_superuser_and_csrf(self):
        self.client.force_login(self.ordinary_user)
        self.assertEqual(
            self.client.get(self.url, HTTP_HOST="momentumteam.app").status_code, 403
        )
        self.client.logout()
        self.assertNotEqual(
            self.client.get(self.url, HTTP_HOST="momentumteam.app").status_code, 200
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(
            csrf_client.post(
                self.url,
                {"expected_ip": "8.8.8.8"},
                HTTP_HOST="momentumteam.app",
                HTTP_CF_CONNECTING_IP="8.8.8.8",
            ).status_code,
            403,
        )
        page = csrf_client.get(self.url, HTTP_HOST="momentumteam.app")
        self.assertEqual(page.status_code, 200)
        csrf = csrf_client.cookies["csrftoken"].value
        response = csrf_client.post(
            self.url,
            {"expected_ip": "8.8.8.8"},
            HTTP_HOST="momentumteam.app",
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_CF_CONNECTING_IP="8.8.8.8",
        )
        self.assertEqual(response.json(), {"result": "matches_expected"})

    @override_settings(INGRESS_IP_PROBE_ENABLED=True, SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_scoped_mode_requires_a_bound_platform_session(self):
        from organizations.models import AccountOwnership
        from organizations.scoped_auth_session import bind_authenticated_session

        AccountOwnership.objects.create(
            user=self.admin,
            login_email="platform@example.test",
            login_email_key="platform@example.test",
            login_email_verified_at=timezone.now(),
        )
        self.assertEqual(
            self.client.get(self.url, HTTP_HOST="momentumteam.app").status_code, 403
        )
        request = RequestFactory().get(self.url, HTTP_HOST="momentumteam.app")
        request.user = self.admin
        request.organization = None
        request._is_platform_domain = True
        request.session = self.client.session
        bind_authenticated_session(request)
        request.session.save()
        self.assertEqual(
            self.client.get(self.url, HTTP_HOST="momentumteam.app").status_code, 200
        )

    @override_settings(INGRESS_IP_PROBE_ENABLED=True)
    def test_probe_is_unavailable_on_tenant_hosts(self):
        from organizations.models import Organization

        Organization.objects.create(
            name="Probe team", slug="probe-team", subdomain="probe-team"
        )
        response = self.client.get(self.url, HTTP_HOST="probe-team.momentumteam.app")
        self.assertNotEqual(response.status_code, 200)

    @override_settings(INGRESS_IP_PROBE_ENABLED=True)
    def test_probe_reports_comparison_without_exposing_addresses(self):
        response = self.client.get(self.url, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])

        for incoming, expected_result in (
            ("8.8.8.8", "matches_expected"),
            ("203.0.113.42", "matches_test_value"),
            ("1.1.1.1", "different"),
            ("invalid", "missing_or_invalid"),
        ):
            with self.subTest(incoming=incoming):
                result = self.client.post(
                    self.url,
                    {"expected_ip": "8.8.8.8"},
                    HTTP_HOST="momentumteam.app",
                    HTTP_CF_CONNECTING_IP=incoming,
                )
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json(), {"result": expected_result})
                self.assertNotContains(result, "8.8.8.8")
                if incoming != "invalid":
                    self.assertNotContains(result, incoming)
                self.assertIn("no-store", result["Cache-Control"])

    @override_settings(INGRESS_IP_PROBE_ENABLED=True)
    def test_probe_does_not_fall_back_to_other_headers(self):
        response = self.client.post(
            self.url,
            {"expected_ip": "8.8.8.8"},
            HTTP_HOST="momentumteam.app",
            REMOTE_ADDR="8.8.8.8",
            HTTP_X_FORWARDED_FOR="8.8.8.8",
        )
        self.assertEqual(response.json(), {"result": "missing_or_invalid"})

    @override_settings(INGRESS_IP_PROBE_ENABLED=True)
    def test_invalid_or_test_address_cannot_be_used_as_expected_ip(self):
        for expected in ("invalid", "203.0.113.42", "10.0.0.1", "127.0.0.1", ""):
            with self.subTest(expected=expected):
                response = self.client.post(
                    self.url,
                    {"expected_ip": expected},
                    HTTP_HOST="momentumteam.app",
                    HTTP_CF_CONNECTING_IP="8.8.8.8",
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json())
                if expected:
                    self.assertNotContains(response, expected, status_code=400)
