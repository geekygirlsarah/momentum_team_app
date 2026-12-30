from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
from threading import Barrier, local
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.db import OperationalError, close_old_connections, connection
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils.crypto import salted_hmac

from organizations import login_challenge
from organizations.login_challenge import issue_challenge, verify_challenge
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


@override_settings(ALLOWED_HOSTS=[".momentumteam.app"])
class LoginConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Race", slug="login-race", subdomain="login-race"
        )
        self.user = get_user_model().objects.create_user(username="race-user")
        AccountOwnership.objects.create(
            user=self.user,
            organization=self.organization,
            login_email="race@example.test",
            login_email_key="race@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )
        session = SessionStore()
        session.create()
        self.session_key = session.session_key

    def request(self):
        request = RequestFactory().post(
            "/login/", HTTP_HOST="login-race.momentumteam.app"
        )
        request.session = SessionStore(session_key=self.session_key)
        request.organization = self.organization
        return request

    def test_competing_correct_codes_authenticate_at_most_once(self):
        issued = issue_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        start = Barrier(8)
        comparison_barrier = Barrier(5)
        thread_state = local()
        compare = login_challenge.constant_time_compare

        def synchronize_comparison(first, second):
            if not getattr(thread_state, "compared", False):
                thread_state.compared = True
                comparison_barrier.wait(timeout=10)
            return compare(first, second)

        def verify():
            close_old_connections()
            try:
                start.wait(timeout=10)
                user = verify_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
                return "accepted" if user else "denied"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        comparison_patch = (
            patch(
                "organizations.login_challenge.constant_time_compare",
                side_effect=synchronize_comparison,
            )
            if connection.vendor == "postgresql"
            else nullcontext()
        )
        with comparison_patch:
            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(lambda _: verify(), range(8)))

        self.assertEqual(results.count("accepted"), 1, results)
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNotNone(challenge.consumed_at)
        self.assertLessEqual(challenge.attempts, 5)
        if connection.vendor == "postgresql":
            self.assertEqual(challenge.attempts, 5)
            self.assertEqual(results.count("denied"), 7, results)
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_competing_issuances_do_not_exceed_address_limit(self):
        now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
        start = Barrier(8)

        def issue(index):
            close_old_connections()
            try:
                start.wait(timeout=10)
                consume_login_issue_limits("race@example.test", f"192.0.2.{index + 1}")
                return "accepted"
            except LoginRateLimitExceeded:
                return "limited"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with patch("organizations.login_rate_limit.timezone.now", return_value=now):
            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(issue, range(8)))
            self.assertLessEqual(results.count("accepted"), 5, results)
            self.assertGreater(results.count("accepted"), 0, results)
            if connection.vendor == "postgresql":
                self.assertEqual(results.count("accepted"), 5, results)
                self.assertEqual(results.count("limited"), 3, results)
            digest = salted_hmac(
                "organizations.login_issue_limit.email",
                "race@example.test",
                algorithm="sha256",
            ).hexdigest()
            bucket = LoginIssueRateLimit.objects.get(key_digest=digest)
            self.assertEqual(bucket.count, results.count("accepted"))

    def test_competing_issuances_do_not_exceed_ip_limit(self):
        now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
        client_ip = "192.0.2.99"
        start = Barrier(2)

        def issue(index):
            close_old_connections()
            try:
                start.wait(timeout=10)
                consume_login_issue_limits(f"ip-race-{index}@example.test", client_ip)
                return "accepted"
            except LoginRateLimitExceeded:
                return "limited"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with patch("organizations.login_rate_limit.timezone.now", return_value=now):
            for index in range(19):
                consume_login_issue_limits(
                    f"ip-race-seed-{index}@example.test", client_ip
                )
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(issue, range(2)))
            self.assertLessEqual(results.count("accepted"), 1, results)
            ip_digest = salted_hmac(
                "organizations.login_issue_limit.ip", client_ip, algorithm="sha256"
            ).hexdigest()
            bucket = LoginIssueRateLimit.objects.get(key_digest=ip_digest)
            self.assertLessEqual(bucket.count, 20)
            if bucket.count < 20:
                consume_login_issue_limits("ip-race-final-slot@example.test", client_ip)
            with self.assertRaises(LoginRateLimitExceeded):
                consume_login_issue_limits("ip-race-over-limit@example.test", client_ip)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count("accepted"), 1, results)
            self.assertEqual(results.count("limited"), 1, results)
        self.assertEqual(
            LoginIssueRateLimit.objects.get(key_digest=ip_digest).count, 20
        )
