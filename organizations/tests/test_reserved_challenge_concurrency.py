from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.db import OperationalError, close_old_connections, connection
from django.test import RequestFactory, TransactionTestCase, override_settings

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    ReservedLoginChallenge,
    UserOrganizationMembership,
)
from organizations.reserved_login_challenge import (
    activate_reserved_challenge,
    issue_reserved_challenge,
    verify_reserved_challenge,
)


@override_settings(ALLOWED_HOSTS=[".momentumteam.app"])
class ReservedChallengeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Race", slug="reserved-race"
        )
        user = get_user_model().objects.create_user(username="reserved-race")
        owner = AccountOwnership.objects.create(
            user=user, organization=self.organization
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.organization, role="Student"
        )
        self.address = reserve_login_address(
            owner, kind="personal", email="race@example.test"
        )
        session = SessionStore()
        session.create()
        self.session_key = session.session_key

    def request(self):
        request = RequestFactory().post(
            "/login/", HTTP_HOST="reserved-race.momentumteam.app"
        )
        request.session = SessionStore(session_key=self.session_key)
        request.organization = self.organization
        return request

    def test_competing_correct_codes_are_consumed_at_most_once(self):
        issued = issue_reserved_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        barrier = Barrier(8)

        def verify(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                result = verify_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
                return "accepted" if result else "denied"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(verify, range(8)))
        self.assertLessEqual(results.count("accepted"), 1, results)
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertLessEqual(challenge.attempts, 5)
        self.assertEqual(challenge.consumed_at is not None, "accepted" in results)
        self.address.refresh_from_db()
        self.assertIsNone(self.address.verified_at)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count("accepted"), 1, results)
            self.assertEqual(results.count("denied"), 7, results)

    def test_competing_wrong_codes_never_exceed_attempt_limit(self):
        issued = issue_reserved_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        wrong = "000000" if issued.code != "000000" else "111111"
        barrier = Barrier(8)

        def verify(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return verify_reserved_challenge(
                    self.request(), issued.challenge_id, wrong
                )
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(verify, range(8)))
        self.assertTrue(all(result is None or result == "locked" for result in results))
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertLessEqual(challenge.attempts, 5)
        self.assertIsNone(challenge.consumed_at)
        if connection.vendor == "postgresql":
            self.assertEqual(challenge.attempts, 5)
            self.assertIsNone(
                verify_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            )

    def test_competing_activations_write_at_most_one_audit_history(self):
        issued = issue_reserved_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        barrier = Barrier(8)

        def activate(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                result = activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
                return "accepted" if result else "denied"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(activate, range(8)))

        self.assertLessEqual(results.count("accepted"), 1, results)
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.address.refresh_from_db()
        accepted = "accepted" in results
        self.assertEqual(challenge.consumed_at is not None, accepted)
        self.assertEqual(self.address.verified_at is not None, accepted)
        events = AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_VERIFIED)
        self.assertEqual(events.count(), int(accepted))
        self.assertEqual(
            LoginAddressAuditDetail.objects.filter(audit_log__in=events).count(),
            int(accepted),
        )
        if connection.vendor == "postgresql":
            self.assertEqual(results.count("accepted"), 1, results)
