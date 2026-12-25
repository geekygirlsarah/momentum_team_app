import logging

from django.test import RequestFactory, SimpleTestCase, override_settings

from GoSAdminPortal.client_ip import get_client_ip


class ClientIPTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @override_settings(DEBUG=False, TESTING=False)
    def test_cloudflare_header_is_used_instead_of_forwarded_for(self):
        request = self.factory.get(
            "/",
            REMOTE_ADDR="192.0.2.10",
            HTTP_CF_CONNECTING_IP="203.0.113.17",
            HTTP_X_FORWARDED_FOR="198.51.100.22, 192.0.2.10",
        )

        self.assertEqual(get_client_ip(request), "203.0.113.17")

    @override_settings(DEBUG=False, TESTING=False)
    def test_missing_or_invalid_cloudflare_header_fails_closed(self):
        request = self.factory.get(
            "/", REMOTE_ADDR="192.0.2.10", HTTP_X_FORWARDED_FOR="203.0.113.17"
        )

        with self.assertLogs("GoSAdminPortal.client_ip", level=logging.WARNING):
            self.assertIsNone(get_client_ip(request))

        request = self.factory.get(
            "/", REMOTE_ADDR="192.0.2.10", HTTP_CF_CONNECTING_IP="not-an-ip"
        )
        with self.assertLogs("GoSAdminPortal.client_ip", level=logging.WARNING):
            self.assertIsNone(get_client_ip(request))

    @override_settings(DEBUG=True, TESTING=False)
    def test_debug_mode_falls_back_to_remote_address(self):
        request = self.factory.get(
            "/", REMOTE_ADDR="192.0.2.10", HTTP_X_FORWARDED_FOR="203.0.113.17"
        )

        self.assertEqual(get_client_ip(request), "192.0.2.10")

    @override_settings(DEBUG=False, TESTING=True)
    def test_test_mode_falls_back_to_remote_address(self):
        request = self.factory.get("/", REMOTE_ADDR="192.0.2.10")

        self.assertEqual(get_client_ip(request), "192.0.2.10")
