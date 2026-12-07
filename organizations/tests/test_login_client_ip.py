from django.test import RequestFactory, SimpleTestCase

from organizations.login_client_ip import ClientIPError, resolve_login_client_ip


class LoginClientIPTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def resolve(self, peer, forwarded=None, trusted_proxies=()):
        meta = {"REMOTE_ADDR": peer}
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        request = self.factory.get("/login/", **meta)
        return resolve_login_client_ip(request, trusted_proxies=trusted_proxies)

    def test_direct_untrusted_peer_ignores_spoofed_header(self):
        self.assertEqual(
            self.resolve("192.0.2.1", "203.0.113.1", ("198.51.100.0/24",)),
            "192.0.2.1",
        )
        self.assertEqual(
            self.resolve("198.51.100.1", "192.0.2.7", ("198.51.100.1",)),
            "192.0.2.7",
        )
        self.assertEqual(self.resolve("::ffff:192.0.2.1", "bad"), "192.0.2.1")
        self.assertEqual(self.resolve("192.0.2.1", "x" * 5000), "192.0.2.1")

    def test_trusted_proxy_chain_selects_first_untrusted_hop_from_right(self):
        self.assertEqual(
            self.resolve(
                "198.51.100.1",
                "203.0.113.99, 192.0.2.7, 198.51.100.2",
                ("198.51.100.0/24",),
            ),
            "192.0.2.7",
        )

    def test_ipv6_proxy_and_ipv4_mapped_client_are_normalized(self):
        self.assertEqual(
            self.resolve(
                "2001:db8:1::1",
                "::ffff:192.0.2.3, 2001:db8:1::2",
                ("2001:db8:1::/48",),
            ),
            "192.0.2.3",
        )
        self.assertEqual(
            self.resolve("::ffff:198.51.100.1", "2001:0db8::1", ("198.51.100.0/24",)),
            "2001:db8::1",
        )

    def test_invalid_or_missing_peer_is_rejected(self):
        for peer in (None, "", "192.0.2.1:1234", "fe80::1%eth0"):
            with self.subTest(peer=peer), self.assertRaises(ClientIPError):
                self.resolve(peer)

    def test_trusted_peer_requires_valid_forwarded_chain(self):
        for forwarded in (
            None,
            "",
            "192.0.2.1,",
            "not-an-ip, 192.0.2.1",
            "192.0.2.1:1234",
            "fe80::1%eth0",
            "unknown",
            "198.51.100.2",
            ",".join(["192.0.2.1"] * 33),
            "x" * 4097,
        ):
            with self.subTest(forwarded=forwarded), self.assertRaises(ClientIPError):
                self.resolve("198.51.100.1", forwarded, ("198.51.100.0/24",))

    def test_maximum_valid_chain_length_is_accepted(self):
        self.assertEqual(
            self.resolve(
                "198.51.100.1",
                ",".join(["192.0.2.1"] + ["198.51.100.2"] * 31),
                ("198.51.100.0/24",),
            ),
            "192.0.2.1",
        )

    def test_invalid_proxy_configuration_is_rejected_even_for_direct_request(self):
        for networks in (
            "198.51.100.0/24",
            ("bad",),
            ("192.0.2.1/24",),
            ("fe80::%eth0/64",),
            ("::ffff:198.51.100.0/120",),
            (None,),
        ):
            with self.subTest(networks=networks), self.assertRaises(ClientIPError):
                self.resolve("192.0.2.1", trusted_proxies=networks)

    def test_only_real_forwarded_header_is_used(self):
        request = self.factory.get(
            "/login/",
            REMOTE_ADDR="198.51.100.1",
            HTTP_X_REAL_IP="192.0.2.1",
            HTTP_FORWARDED="for=192.0.2.1",
        )
        with self.assertRaises(ClientIPError):
            resolve_login_client_ip(request, trusted_proxies=("198.51.100.0/24",))
