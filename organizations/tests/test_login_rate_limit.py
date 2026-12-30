from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.test import RequestFactory, TestCase, override_settings

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.login_challenge import issue_challenge
from organizations.login_client_ip import ClientIPError, resolve_login_client_ip
from organizations.login_rate_limit import (
    LoginRateLimitExceeded,
    consume_login_issue_limits,
)
from organizations.models import (
    AccountOwnership,
    LoginIssueRateLimit,
    Organization,
    ScopedLoginChallenge,
    UserOrganizationMembership,
)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
)
class LoginIssueRateLimitTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Alpha", slug="rate-alpha", subdomain="rate-alpha"
        )
        self.factory = RequestFactory()
        self.session = SessionStore()
        self.session.create()
        self.now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
        self.clock = patch(
            "organizations.login_rate_limit.timezone.now", return_value=self.now
        )
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def request(self, host="rate-alpha.momentumteam.app"):
        request = self.factory.post("/login/", HTTP_HOST=host)
        request.session = self.session
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def test_issue_limits_fresh_codes_across_hosts_and_ips(self):
        for n in range(5):
            issue_challenge(
                self.request(), "Someone@example.test", client_ip=f"192.0.2.{n + 1}"
            )
        with self.assertRaises(LoginRateLimitExceeded):
            issue_challenge(
                self.request("momentumteam.app"),
                " someone@EXAMPLE.test ",
                client_ip="192.0.2.100",
            )
        self.assertEqual(ScopedLoginChallenge.objects.count(), 5)

    def test_known_and_unknown_accounts_share_the_same_limit(self):
        user = get_user_model().objects.create_user(username="limit-test")
        AccountOwnership.objects.create(
            user=user,
            organization=self.organization,
            login_email="known@example.test",
            login_email_key="known@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.organization, role="Mentor"
        )
        for email in ("known@example.test", "unknown@example.test"):
            for _ in range(5):
                result = issue_challenge(self.request(), email, client_ip="192.0.2.1")
                self.assertEqual(
                    result.recipient is not None, email.startswith("known")
                )
            with self.assertRaises(LoginRateLimitExceeded):
                issue_challenge(self.request(), email, client_ip="192.0.2.1")

    def test_ip_limit_applies_across_different_email_addresses(self):
        for n in range(20):
            consume_login_issue_limits(f"user{n}@example.test", "192.0.2.1")
        with self.assertRaises(LoginRateLimitExceeded):
            consume_login_issue_limits("other@example.test", "192.0.2.1")
        consume_login_issue_limits("other@example.test", "192.0.2.2")

    def test_only_cloudflare_header_changes_the_issuance_budget(self):
        for n in range(20):
            request = self.request()
            request.META["REMOTE_ADDR"] = "198.51.100.1"
            request.META["HTTP_CF_CONNECTING_IP"] = "192.0.2.1"
            request.META["HTTP_X_FORWARDED_FOR"] = f"203.0.113.{n + 1}"
            client_ip = resolve_login_client_ip(request)
            issue_challenge(request, f"user{n}@example.test", client_ip=client_ip)
        request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.100, 192.0.2.1"
        with self.assertRaises(LoginRateLimitExceeded):
            issue_challenge(
                request,
                "other@example.test",
                client_ip=resolve_login_client_ip(request),
            )
        self.assertEqual(ScopedLoginChallenge.objects.count(), 20)

    def test_missing_cloudflare_header_cannot_reach_issuance(self):
        request = self.request()
        request.META["REMOTE_ADDR"] = "198.51.100.1"
        with self.assertRaises(ClientIPError):
            issue_challenge(
                request,
                "user@example.test",
                client_ip=resolve_login_client_ip(request),
            )
        self.assertFalse(ScopedLoginChallenge.objects.exists())
        self.assertFalse(LoginIssueRateLimit.objects.exists())

    def test_limits_reset_at_window_boundary(self):
        for _ in range(5):
            consume_login_issue_limits("a@example.test", "192.0.2.1")
        with self.assertRaises(LoginRateLimitExceeded) as error:
            consume_login_issue_limits("a@example.test", "192.0.2.1")
        self.assertTrue(error.exception.email_limited)
        self.assertFalse(error.exception.ip_limited)
        with patch(
            "organizations.login_rate_limit.timezone.now",
            return_value=self.now + timedelta(hours=1),
        ):
            consume_login_issue_limits("a@example.test", "192.0.2.1")

    def test_ip_limit_exposes_only_the_limit_category(self):
        for n in range(20):
            consume_login_issue_limits(f"user{n}@example.test", "192.0.2.1")
        with self.assertRaises(LoginRateLimitExceeded) as error:
            consume_login_issue_limits("other@example.test", "192.0.2.1")
        self.assertTrue(error.exception.ip_limited)
        self.assertFalse(error.exception.email_limited)
        self.assertNotIn("other@example.test", str(error.exception))
        self.assertNotIn("192.0.2.1", str(error.exception))

    def test_missing_or_unparseable_ip_is_rejected(self):
        for ip in (
            None,
            "",
            "unknown",
            "192.0.2.1, 192.0.2.2",
            "not-an-ip",
            "fe80::1%eth0",
        ):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                consume_login_issue_limits("a@example.test", ip)
        self.assertFalse(LoginIssueRateLimit.objects.exists())

    def test_invalid_email_counts_toward_ip_limit_without_creating_email_buckets(self):
        for n in range(20):
            with self.assertRaises(ValidationError):
                issue_challenge(self.request(), f"invalid-{n}", client_ip="192.0.2.1")
        self.assertEqual(LoginIssueRateLimit.objects.count(), 1)
        self.assertEqual(LoginIssueRateLimit.objects.get().count, 20)
        with self.assertRaises(LoginRateLimitExceeded):
            issue_challenge(self.request(), "invalid", client_ip="192.0.2.1")
        self.assertFalse(ScopedLoginChallenge.objects.exists())
        with self.assertRaises(ValidationError):
            issue_challenge(self.request(), "invalid", client_ip="192.0.2.2")

    def test_malformed_and_valid_requests_share_ip_budget_across_hosts(self):
        for _ in range(19):
            with self.assertRaises(ValidationError):
                issue_challenge(self.request(), "invalid", client_ip="192.0.2.1")
        issue_challenge(
            self.request("momentumteam.app"), "a@example.test", client_ip="192.0.2.1"
        )
        with self.assertRaises(LoginRateLimitExceeded):
            issue_challenge(self.request(), "b@example.test", client_ip="192.0.2.1")
        self.assertEqual(ScopedLoginChallenge.objects.count(), 1)
        self.assertEqual(
            sorted(LoginIssueRateLimit.objects.values_list("count", flat=True)),
            [1, 1, 20],
        )

    def test_invalid_types_and_oversized_email_count_toward_ip_limit(self):
        for value in (None, [], "", "x" * 255):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                consume_login_issue_limits(value, "192.0.2.1")
        self.assertEqual(LoginIssueRateLimit.objects.get().count, 4)

    def test_invalid_requests_use_normalized_ip_and_reset_on_window_boundary(self):
        for _ in range(20):
            with self.assertRaises(ValidationError):
                consume_login_issue_limits("invalid", "192.0.2.1")
        with self.assertRaises(LoginRateLimitExceeded):
            consume_login_issue_limits("invalid", "::ffff:192.0.2.1")
        with patch(
            "organizations.login_rate_limit.timezone.now",
            return_value=self.now + timedelta(minutes=1),
        ):
            with self.assertRaises(ValidationError):
                consume_login_issue_limits("invalid", "192.0.2.1")

    def test_stored_keys_do_not_contain_email_or_ip(self):
        consume_login_issue_limits("a@example.test", "192.0.2.1")
        for bucket in LoginIssueRateLimit.objects.all():
            self.assertNotIn("a@example.test", bucket.key_digest)
            self.assertNotIn("192.0.2.1", bucket.key_digest)

    def test_ipv6_equivalent_forms_share_ip_limit(self):
        for n in range(20):
            consume_login_issue_limits(f"user{n}@example.test", "2001:db8::1")
        with self.assertRaises(LoginRateLimitExceeded):
            consume_login_issue_limits("another@example.test", "2001:0db8:0:0:0:0:0:1")

    def test_ipv4_mapped_ipv6_shares_ipv4_limit(self):
        for n in range(20):
            consume_login_issue_limits(f"user{n}@example.test", "192.0.2.1")
        with self.assertRaises(LoginRateLimitExceeded):
            consume_login_issue_limits("another@example.test", "::ffff:192.0.2.1")

    def test_database_failure_does_not_issue_a_challenge(self):
        with patch(
            "organizations.login_rate_limit.LoginIssueRateLimit.objects.get_or_create",
            side_effect=DatabaseError("database unavailable"),
        ):
            with self.assertRaises(DatabaseError):
                issue_challenge(self.request(), "a@example.test", client_ip="192.0.2.1")
            with self.assertRaises(DatabaseError):
                issue_challenge(self.request(), "invalid", client_ip="192.0.2.1")
        self.assertFalse(ScopedLoginChallenge.objects.exists())
