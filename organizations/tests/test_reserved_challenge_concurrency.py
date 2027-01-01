from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.db import (
    IntegrityError,
    OperationalError,
    close_old_connections,
    connection,
    transaction,
)
from django.test import RequestFactory, TransactionTestCase, override_settings

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    ReservedLoginChallenge,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.reserved_login_challenge import (
    activate_reserved_challenge,
    issue_reserved_challenge,
    log_event,
    verify_reserved_challenge,
)
from organizations.reserved_login_lookup import find_organization_login_address
from organizations.utils import update_organization_settings


def waits_for_postgres_lock(pid, finished):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [pid]
            )
            result = cursor.fetchone()
        if result and result[0] == "Lock":
            return True
        if finished.wait(timeout=0.05):
            return False
    return False


@override_settings(
    ALLOWED_HOSTS=[".momentumteam.app"],
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class ReservedChallengeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Race", subdomain="reserved-race"
        )
        self.user = get_user_model().objects.create_user(username="reserved-race")
        owner = AccountOwnership.objects.create(
            user=self.user, organization=self.organization
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Student"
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

    def assert_cross_store_claim_serializes(self, first_kind, commit):
        user = get_user_model().objects.create_user(username="legacy-race")
        legacy = AccountOwnership.objects.create(
            user=user, organization=self.organization
        )
        reserved_owner_id = self.address.ownership_id
        key = "claim-race@example.test"
        writer_ready = Event()
        release_writer = Event()
        competitor_started = Event()
        competitor_finished = Event()
        competitor_pid = []

        def claim(kind):
            if kind == "legacy":
                AccountOwnership.objects.filter(pk=legacy.pk).update(
                    login_email=key, login_email_key=key
                )
            else:
                ScopedLoginAddress.objects.create(
                    ownership_id=reserved_owner_id,
                    organization_id=self.organization.pk,
                    kind="organization",
                    email=key,
                    email_key=key,
                )

        def first_writer():
            close_old_connections()
            try:
                with transaction.atomic():
                    claim(first_kind)
                    writer_ready.set()
                    if not release_writer.wait(timeout=10):
                        raise AssertionError("First claim was not released.")
                    if not commit:
                        transaction.set_rollback(True)
            finally:
                close_old_connections()

        def competitor():
            close_old_connections()
            try:
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        competitor_pid.append(cursor.fetchone()[0])
                competitor_started.set()
                try:
                    claim("reserved" if first_kind == "legacy" else "legacy")
                except IntegrityError:
                    return "duplicate"
                except OperationalError as exc:
                    if (
                        connection.vendor != "sqlite"
                        or "locked" not in str(exc).lower()
                    ):
                        raise
                    return "locked"
                return "claimed"
            finally:
                competitor_finished.set()
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            writer = executor.submit(first_writer)
            try:
                self.assertTrue(writer_ready.wait(timeout=10))
                competing = executor.submit(competitor)
                self.assertTrue(competitor_started.wait(timeout=10))
                if connection.vendor == "postgresql":
                    lock_observed = waits_for_postgres_lock(
                        competitor_pid[0], competitor_finished
                    )
            finally:
                release_writer.set()
            writer.result(timeout=20)
            outcome = competing.result(timeout=20)

        if connection.vendor == "postgresql":
            self.assertTrue(lock_observed)
            self.assertEqual(outcome, "duplicate" if commit else "claimed")
        else:
            expected = ("duplicate", "locked") if commit else ("claimed", "locked")
            self.assertIn(outcome, expected)

        legacy_exists = AccountOwnership.objects.filter(
            pk=legacy.pk, login_email_key=key
        ).exists()
        reserved_exists = ScopedLoginAddress.objects.filter(
            ownership_id=reserved_owner_id, email_key=key
        ).exists()
        self.assertEqual(
            legacy_exists,
            (commit and first_kind == "legacy")
            or (outcome == "claimed" and first_kind == "reserved"),
        )
        self.assertEqual(
            reserved_exists,
            (commit and first_kind == "reserved")
            or (outcome == "claimed" and first_kind == "legacy"),
        )
        self.assertLessEqual(int(legacy_exists) + int(reserved_exists), 1)

    def test_legacy_claim_commit_serializes_reserved_writer(self):
        self.assert_cross_store_claim_serializes("legacy", commit=True)

    def test_legacy_claim_rollback_releases_reserved_writer(self):
        self.assert_cross_store_claim_serializes("legacy", commit=False)

    def test_reserved_claim_commit_serializes_legacy_writer(self):
        self.assert_cross_store_claim_serializes("reserved", commit=True)

    def test_reserved_claim_rollback_releases_legacy_writer(self):
        self.assert_cross_store_claim_serializes("reserved", commit=False)

    def test_same_address_in_other_tenant_does_not_wait_for_claim(self):
        other_org = Organization.objects.create(
            name="Other", subdomain="other-claim-race"
        )
        other_user = get_user_model().objects.create_user(username="other-claim-race")
        other_owner = AccountOwnership.objects.create(
            user=other_user, organization=other_org
        )
        key = "separate-scopes@example.test"
        writer_ready = Event()
        release_writer = Event()
        competitor_finished = Event()

        def first_writer():
            close_old_connections()
            try:
                with transaction.atomic():
                    AccountOwnership.objects.filter(
                        pk=self.address.ownership_id
                    ).update(login_email=key, login_email_key=key)
                    writer_ready.set()
                    if not release_writer.wait(timeout=10):
                        raise AssertionError("First claim was not released.")
            finally:
                close_old_connections()

        def competitor():
            close_old_connections()
            try:
                try:
                    ScopedLoginAddress.objects.create(
                        ownership_id=other_owner.pk,
                        organization_id=other_org.pk,
                        kind="personal",
                        email=key,
                        email_key=key,
                    )
                except OperationalError as exc:
                    if (
                        connection.vendor != "sqlite"
                        or "locked" not in str(exc).lower()
                    ):
                        raise
                    return "locked"
                return "claimed"
            finally:
                competitor_finished.set()
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            writer = executor.submit(first_writer)
            try:
                self.assertTrue(writer_ready.wait(timeout=10))
                competing = executor.submit(competitor)
                if connection.vendor == "postgresql":
                    finished_without_wait = competitor_finished.wait(timeout=5)
            finally:
                release_writer.set()
            writer.result(timeout=20)
            outcome = competing.result(timeout=20)

        if connection.vendor == "postgresql":
            self.assertTrue(finished_without_wait)
            self.assertEqual(outcome, "claimed")
        else:
            self.assertIn(outcome, ("claimed", "locked"))
        self.assertTrue(
            AccountOwnership.objects.filter(
                pk=self.address.ownership_id, login_email_key=key
            ).exists()
        )
        self.assertEqual(
            ScopedLoginAddress.objects.filter(
                ownership_id=other_owner.pk, email_key=key
            ).exists(),
            outcome == "claimed",
        )

    def assert_eligibility_write_waits_for_activation(self, change):
        issued = issue_reserved_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        audit_started = Event()
        writer_started = Event()
        writer_finished = Event()
        writer_pid = []
        lock_observed = []

        def delayed_audit(*args, **kwargs):
            audit_started.set()
            if not writer_started.wait(timeout=10):
                raise AssertionError("Eligibility writer did not start.")
            if connection.vendor == "postgresql":
                lock_observed.append(
                    waits_for_postgres_lock(writer_pid[0], writer_finished)
                )
            return log_event(*args, **kwargs)

        def activate():
            close_old_connections()
            try:
                return activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            finally:
                close_old_connections()

        def write():
            close_old_connections()
            try:
                if not audit_started.wait(timeout=10):
                    raise AssertionError("Activation did not reach audit.")
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        writer_pid.append(cursor.fetchone()[0])
                writer_started.set()
                try:
                    change()
                except OperationalError as exc:
                    if (
                        connection.vendor != "sqlite"
                        or "locked" not in str(exc).lower()
                    ):
                        raise
                    return "locked"
                return "updated"
            finally:
                writer_finished.set()
                close_old_connections()

        with patch(
            "organizations.reserved_login_challenge.log_event",
            side_effect=delayed_audit,
        ):
            with ThreadPoolExecutor(max_workers=2) as executor:
                activation = executor.submit(activate)
                writer = executor.submit(write)
                result = activation.result(timeout=20)
                outcome = writer.result(timeout=20)
        self.assertIsNotNone(result)
        if connection.vendor == "postgresql":
            self.assertEqual(lock_observed, [True])
            self.assertEqual(outcome, "updated")
        else:
            self.assertIn(outcome, ("updated", "locked"))
        return outcome

    def test_account_deactivation_waits_for_activation(self):
        self.assert_eligibility_write_waits_for_activation(
            lambda: get_user_model()
            .objects.filter(pk=self.user.pk)
            .update(is_active=False)
        )

    def test_membership_revocation_waits_for_activation(self):
        self.assert_eligibility_write_waits_for_activation(
            lambda: UserOrganizationMembership.objects.filter(
                pk=self.membership.pk
            ).update(is_active=False)
        )

    def test_policy_change_waits_for_activation(self):
        self.assert_eligibility_write_waits_for_activation(
            lambda: update_organization_settings(
                self.organization, {"force_student_org_email": True}
            )
        )

    def test_new_restrictive_membership_waits_for_activation(self):
        update_organization_settings(
            self.organization,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        outcome = self.assert_eligibility_write_waits_for_activation(
            lambda: UserOrganizationMembership.objects.create(
                user_id=self.user.pk,
                organization_id=self.organization.pk,
                role="Mentor",
            )
        )
        if outcome == "updated":
            self.assertIsNone(
                find_organization_login_address("race@example.test", self.organization)
            )

    def assert_pending_eligibility_change_denies_activation(self, change):
        issued = issue_reserved_challenge(
            self.request(), "race@example.test", client_ip="192.0.2.1"
        )
        writer_ready = Event()
        release_writer = Event()
        activation_started = Event()
        activation_finished = Event()
        activation_pid = []

        def write():
            close_old_connections()
            try:
                with transaction.atomic():
                    change()
                    writer_ready.set()
                    if not release_writer.wait(timeout=10):
                        raise AssertionError("Eligibility writer was not released.")
            finally:
                close_old_connections()

        def activate():
            close_old_connections()
            try:
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        activation_pid.append(cursor.fetchone()[0])
                activation_started.set()
                try:
                    return activate_reserved_challenge(
                        self.request(), issued.challenge_id, issued.code
                    )
                except OperationalError as exc:
                    if (
                        connection.vendor != "sqlite"
                        or "locked" not in str(exc).lower()
                    ):
                        raise
                    return "locked"
            finally:
                activation_finished.set()
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            writer = executor.submit(write)
            self.assertTrue(writer_ready.wait(timeout=10))
            activation = executor.submit(activate)
            self.assertTrue(activation_started.wait(timeout=10))
            if connection.vendor == "postgresql":
                lock_observed = waits_for_postgres_lock(
                    activation_pid[0], activation_finished
                )
            release_writer.set()
            writer.result(timeout=20)
            result = activation.result(timeout=20)
        if connection.vendor == "postgresql":
            self.assertTrue(lock_observed)
            self.assertIsNone(result)
        else:
            self.assertIn(result, (None, "locked"))
        self.assertIsNone(
            ReservedLoginChallenge.objects.get(pk=issued.challenge_id).consumed_at
        )
        self.address.refresh_from_db()
        self.assertIsNone(self.address.verified_at)

    def test_account_revoked_before_lock_is_denied(self):
        self.assert_pending_eligibility_change_denies_activation(
            lambda: get_user_model()
            .objects.filter(pk=self.user.pk)
            .update(is_active=False)
        )

    def test_membership_revoked_before_lock_is_denied(self):
        self.assert_pending_eligibility_change_denies_activation(
            lambda: UserOrganizationMembership.objects.filter(
                pk=self.membership.pk
            ).update(is_active=False)
        )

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
