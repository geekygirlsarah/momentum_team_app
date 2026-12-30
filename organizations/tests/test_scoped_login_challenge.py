from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momentum.middleware import OrganizationMiddleware
from organizations.login_address_reservation import reserve_login_address
from organizations.login_challenge import issue_challenge, verify_challenge
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginChallenge,
    UserOrganizationMembership,
)
from organizations.tests.identity_migration_helpers import legacy_identity_collisions
from organizations.utils import get_organization_settings, update_organization_settings


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "unknown.example.test"],
)
class ScopedLoginChallengeTests(TransactionTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="challenge-alpha"
        )
        self.beta = Organization.objects.create(name="Beta", subdomain="challenge-beta")
        self.user = get_user_model().objects.create_user(username="challenge-user")
        self.owner = AccountOwnership.objects.create(
            user=self.user,
            organization=self.alpha,
            login_email="Person@example.test",
            login_email_key=normalize_login_email("Person@example.test"),
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.alpha, role="Mentor"
        )
        self.session = SessionStore()
        self.session.create()

    def request(self, host="challenge-alpha.momentumteam.app", session=None):
        request = self.factory.post("/login/", HTTP_HOST=host)
        request.session = session if session is not None else self.session
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def issue(self, email="person@example.test", request=None):
        return issue_challenge(request or self.request(), email, client_ip="192.0.2.1")

    def test_code_is_hashed_session_bound_and_single_use(self):
        issued = self.issue()
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertNotIn(issued.code, challenge.code_digest)
        self.assertEqual(issued.recipient, "Person@example.test")
        self.assertEqual(
            verify_challenge(self.request(), issued.challenge_id, issued.code),
            self.user,
        )
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_consumption_update_rechecks_unconsumed_state_outside_eligibility_query(
        self,
    ):
        issued = self.issue()
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(
                verify_challenge(self.request(), issued.challenge_id, issued.code),
                self.user,
            )

        consumption_updates = []
        for query in queries:
            sql = query["sql"].lower()
            if (
                not sql.startswith("update ")
                or " set " not in sql
                or " where " not in sql
            ):
                continue
            assignments = sql.split(" set ", 1)[1].split(" where ", 1)[0]
            if "consumed_at" in assignments:
                consumption_updates.append(sql)

        self.assertEqual(len(consumption_updates), 1)
        where_clause = consumption_updates[0].split(" where ", 1)[1]
        outer_where = where_clause.split(" in (select", 1)[0]
        self.assertIn("consumed_at", outer_where)
        self.assertIn("is null", outer_where)

    def test_expired_code_and_attempt_limit_fail_closed(self):
        issued = self.issue()
        ScopedLoginChallenge.objects.filter(pk=issued.challenge_id).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        issued = self.issue()
        wrong = "000000" if issued.code != "000000" else "111111"
        for _ in range(5):
            self.assertIsNone(
                verify_challenge(self.request(), issued.challenge_id, wrong)
            )
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        issued = self.issue()
        wrong = "000000" if issued.code != "000000" else "111111"
        for _ in range(4):
            self.assertIsNone(
                verify_challenge(self.request(), issued.challenge_id, wrong)
            )
        self.assertEqual(
            verify_challenge(self.request(), issued.challenge_id, issued.code),
            self.user,
        )

    def test_expiry_is_exclusive_at_the_exact_boundary(self):
        issued = self.issue()
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)

        with patch(
            "organizations.login_challenge.timezone.now",
            return_value=challenge.expires_at,
        ):
            self.assertIsNone(
                verify_challenge(self.request(), issued.challenge_id, issued.code)
            )

        with patch(
            "organizations.login_challenge.timezone.now",
            return_value=challenge.expires_at - timedelta(microseconds=1),
        ):
            self.assertEqual(
                verify_challenge(self.request(), issued.challenge_id, issued.code),
                self.user,
            )

    def test_malformed_ids_and_codes_fail_without_raising(self):
        issued = self.issue()
        self.assertIsNone(verify_challenge(self.request(), "not-a-uuid", issued.code))

        for index, code in enumerate(
            ("１２３４５６", "12345 ", "123456\n", None, 123456)
        ):
            with self.subTest(code=code):
                challenge = self.issue(f"malformed-{index}@example.test")
                self.assertIsNone(
                    verify_challenge(self.request(), challenge.challenge_id, code)
                )

    def test_other_host_or_browser_session_cannot_verify(self):
        issued = self.issue()
        other_session = SessionStore()
        other_session.create()
        for request in (
            self.request("challenge-beta.momentumteam.app"),
            self.request("momentumteam.app"),
            self.request("unknown.example.test"),
            self.request(session=other_session),
        ):
            with self.subTest(
                host=request.get_host(), session=request.session.session_key
            ):
                self.assertIsNone(
                    verify_challenge(request, issued.challenge_id, issued.code)
                )
        self.assertEqual(
            verify_challenge(self.request(), issued.challenge_id, issued.code),
            self.user,
        )

    def test_unknown_account_creates_unusable_challenge(self):
        issued = self.issue("unknown@example.test")
        self.assertIsNone(issued.recipient)
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        self.owner.login_email = "unknown@example.test"
        self.owner.login_email_key = "unknown@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_changed_address_or_revoked_eligibility_invalidates_code(self):
        for target in ("membership", "user", "organization", "address"):
            with self.subTest(target=target):
                issued = self.issue()
                if target == "address":
                    self.owner.login_email = "changed@example.test"
                    self.owner.login_email_key = "changed@example.test"
                    self.owner.save(update_fields=["login_email", "login_email_key"])
                else:
                    obj = {
                        "membership": self.membership,
                        "user": self.user,
                        "organization": self.alpha,
                    }[target]
                    obj.is_active = False
                    obj.save(update_fields=["is_active"])
                self.assertIsNone(
                    verify_challenge(self.request(), issued.challenge_id, issued.code)
                )
                if target == "address":
                    self.owner.login_email = "Person@example.test"
                    self.owner.login_email_key = "person@example.test"
                    self.owner.save(update_fields=["login_email", "login_email_key"])
                else:
                    obj.is_active = True
                    obj.save(update_fields=["is_active"])

    def test_forced_organization_email_policy_blocks_code_issuance(self):
        self.alpha.set_setting("org_account_enabled", True, save=False)
        self.alpha.set_setting("org_email_domain", "school.example", save=False)
        self.alpha.set_setting("force_mentor_org_email", True, save=False)
        update_organization_settings(self.alpha, get_organization_settings(self.alpha))
        self.membership.role = "Mentor"
        self.membership.save(update_fields=["role"])

        issued = self.issue()

        self.assertIsNone(issued.recipient)
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_forced_organization_email_policy_is_rechecked_when_code_is_consumed(self):
        issued = self.issue()
        self.alpha.set_setting("org_account_enabled", True, save=False)
        self.alpha.set_setting("org_email_domain", "school.example", save=False)
        self.alpha.set_setting("force_mentor_org_email", True, save=False)
        update_organization_settings(self.alpha, get_organization_settings(self.alpha))
        self.membership.role = "Mentor"
        self.membership.save(update_fields=["role"])

        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNotNone(challenge.consumed_at)

    def test_unknown_host_and_missing_session_are_rejected(self):
        with self.assertRaises(PermissionDenied):
            self.issue(request=self.request("unknown.example.test"))
        with self.assertRaises(PermissionDenied):
            self.issue(request=self.request(session=SessionStore()))

    def test_identity_key_mismatch_never_delivers(self):
        self.owner.login_email = "someone-else@example.test"
        self.owner.save(update_fields=["login_email"])
        with self.assertLogs("organizations.login_challenge", level="WARNING"):
            issued = self.issue()
        self.assertIsNone(issued.recipient)
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    @legacy_identity_collisions
    def test_collision_after_issuance_denies_verification_and_further_delivery(self):
        issued = self.issue()
        reserve_login_address(self.owner, kind="personal", email="person@example.test")
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(challenge.consumed_at)
        with self.assertLogs("organizations.login_identity", level="WARNING"):
            self.assertIsNone(self.issue().recipient)

    def test_foreign_reservation_does_not_invalidate_code(self):
        issued = self.issue()
        other_user = get_user_model().objects.create_user(username="foreign-owner")
        other_owner = AccountOwnership.objects.create(
            user=other_user, organization=self.beta
        )
        reserve_login_address(other_owner, kind="personal", email="person@example.test")
        self.assertEqual(
            verify_challenge(self.request(), issued.challenge_id, issued.code),
            self.user,
        )

    @legacy_identity_collisions
    def test_platform_collision_after_issuance_denies_verification(self):
        user = get_user_model().objects.create_superuser(username="challenge-admin")
        owner = AccountOwnership.objects.create(
            user=user,
            organization=None,
            login_email="Person@example.test",
            login_email_key="person@example.test",
        )
        platform = self.request("momentumteam.app")
        issued = self.issue(request=platform)
        reserve_login_address(owner, kind="personal", email="person@example.test")
        self.assertIsNone(verify_challenge(platform, issued.challenge_id, issued.code))
        challenge = ScopedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(challenge.consumed_at)

    def test_platform_identity_is_bound_to_platform_host(self):
        user = get_user_model().objects.create_superuser(username="challenge-admin")
        AccountOwnership.objects.create(
            user=user,
            organization=None,
            login_email="Person@example.test",
            login_email_key="person@example.test",
        )
        platform = self.request("momentumteam.app")
        issued = self.issue(request=platform)
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )
        self.assertEqual(
            verify_challenge(platform, issued.challenge_id, issued.code), user
        )

    def test_session_rotation_invalidates_existing_challenge(self):
        issued = self.issue()
        self.session.cycle_key()
        self.assertIsNone(
            verify_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_challenge_repr_does_not_expose_code_or_email(self):
        issued = self.issue()
        self.assertNotIn(issued.code, repr(issued))
        self.assertNotIn(issued.recipient, repr(issued))
