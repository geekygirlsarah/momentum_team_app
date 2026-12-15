from django.test import RequestFactory, SimpleTestCase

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
