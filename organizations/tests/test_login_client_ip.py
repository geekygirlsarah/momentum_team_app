import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import (
    Client,
    RequestFactory,
    SimpleTestCase,
    TestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.login_client_ip import ClientIPError, resolve_login_client_ip


class LoginClientIPTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def resolve(
        self, client_ip=None, *, remote_addr="192.0.2.1", forwarded=None, host=None
    ):
        meta = {"REMOTE_ADDR": remote_addr}
        if client_ip is not None:
            meta["HTTP_CF_CONNECTING_IP"] = client_ip
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        if host is not None:
            meta["HTTP_HOST"] = host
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

    def test_header_length_and_whitespace_boundaries_fail_closed(self):
        for value in (
            "x" * 64,
            " 203.0.113.7",
            "203.0.113.7 ",
            "203.0.113.7\n",
            "203.0.113.7\r\n",
        ):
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
        DEBUG=True,
        LOCAL_LOGIN_IP_ENABLED=True,
        ALLOWED_HOSTS=[".localhost", "127.0.0.1", "[::1]", "example.test"],
    )
    def test_local_opt_in_uses_only_loopback_peer_on_local_host(self):
        for peer, host, expected in (
            ("127.0.0.1", "team.localhost:8000", "127.0.0.1"),
            ("::1", "[::1]:8000", "::1"),
            ("::ffff:127.0.0.1", "localhost:8000", "127.0.0.1"),
        ):
            with self.subTest(peer=peer, host=host):
                self.assertEqual(
                    self.resolve(
                        "203.0.113.1",
                        remote_addr=peer,
                        forwarded="203.0.113.2",
                        host=host,
                    ),
                    expected,
                )
        for peer, host in (
            ("192.0.2.1", "team.localhost"),
            ("127.0.0.1", "example.test"),
            ("invalid", "team.localhost"),
        ):
            with self.subTest(peer=peer, host=host), self.assertRaises(ClientIPError):
                self.resolve(remote_addr=peer, host=host)
        with self.assertRaises(ClientIPError):
            self.resolve("203.0.113.1", remote_addr="192.0.2.1", host="team.localhost")
        self.assertEqual(
            self.resolve("203.0.113.1", remote_addr="127.0.0.1", host="example.test"),
            "203.0.113.1",
        )

    @override_settings(
        DEBUG=False, LOCAL_LOGIN_IP_ENABLED=True, ALLOWED_HOSTS=[".localhost"]
    )
    def test_local_opt_in_never_uses_loopback_when_debug_is_off(self):
        with self.assertRaises(ClientIPError):
            self.resolve(remote_addr="127.0.0.1", host="team.localhost")

    @override_settings(
        DEBUG=True, LOCAL_LOGIN_IP_ENABLED=False, ALLOWED_HOSTS=[".localhost"]
    )
    def test_localhost_without_opt_in_still_fails_closed(self):
        with self.assertRaises(ClientIPError):
            self.resolve(remote_addr="127.0.0.1", host="team.localhost")

    def test_local_opt_in_is_rejected_for_production_or_render(self):
        settings_path = (
            Path(__file__).resolve().parents[2] / "GoSAdminPortal" / "settings.py"
        )
        for environment in (
            {"DEBUG": "False", "LOCAL_LOGIN_IP_ENABLED": "true"},
            {"DEBUG": "True", "LOCAL_LOGIN_IP_ENABLED": "true", "RENDER": "true"},
            {
                "DEBUG": "True",
                "LOCAL_LOGIN_IP_ENABLED": "true",
                "RENDER_SERVICE_ID": "id",
            },
        ):
            with (
                self.subTest(environment=environment),
                patch.dict(os.environ, environment, clear=True),
                patch("dotenv.load_dotenv"),
                self.assertRaisesMessage(
                    ImproperlyConfigured, "LOCAL_LOGIN_IP_ENABLED"
                ),
            ):
                runpy.run_path(str(settings_path))

    def test_local_opt_in_defaults_off_and_can_be_explicitly_enabled(self):
        settings_path = (
            Path(__file__).resolve().parents[2] / "GoSAdminPortal" / "settings.py"
        )
        for value, expected in (("", False), ("true", True)):
            with (
                self.subTest(value=value),
                patch.dict(
                    os.environ,
                    {"DEBUG": "True", "LOCAL_LOGIN_IP_ENABLED": value},
                    clear=True,
                ),
                patch("dotenv.load_dotenv"),
            ):
                config = runpy.run_path(str(settings_path))
            self.assertIs(config["LOCAL_LOGIN_IP_ENABLED"], expected)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
)
class IngressIPProbeTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(username="probe-admin")
        self.ordinary_user = get_user_model().objects.create_user(username="probe-user")
        scoped_login(self.client, self.admin, platform=True)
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
        scoped_login(csrf_client, self.admin, platform=True)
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
        unbound_client = Client()
        unbound_client.force_login(self.admin)
        self.assertEqual(
            unbound_client.get(self.url, HTTP_HOST="momentumteam.app").status_code,
            403,
        )
        scoped_login(self.client, self.admin, platform=True)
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

    @override_settings(
        DEBUG=True,
        LOCAL_LOGIN_IP_ENABLED=True,
        INGRESS_IP_PROBE_ENABLED=True,
        SCOPED_AUTH_ROUTES_ENABLED=False,
        ALLOWED_HOSTS=["localhost"],
    )
    def test_probe_never_uses_local_login_fallback(self):
        response = self.client.post(
            self.url,
            {"expected_ip": "8.8.8.8"},
            HTTP_HOST="localhost",
            REMOTE_ADDR="127.0.0.1",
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
