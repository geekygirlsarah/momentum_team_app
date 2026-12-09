from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from django.utils.crypto import salted_hmac

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.login_address_reservation import reserve_login_address
from organizations.login_rate_limit import (
    LoginRateLimitExceeded,
    consume_login_issue_limits,
)
from organizations.models import (
    AccountOwnership,
    Organization,
    ReservedLoginChallenge,
    UserOrganizationMembership,
)
from organizations.reserved_login_challenge import (
    _identity_digest,
    issue_reserved_challenge,
)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "unknown.example.test"],
)
class ReservedLoginChallengeIssuanceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Alpha",
            slug="reserved-challenge-alpha",
            subdomain="reserved-challenge-alpha",
            settings={
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        self.other = Organization.objects.create(
            name="Beta",
            slug="reserved-challenge-beta",
            subdomain="reserved-challenge-beta",
        )
        self.user = get_user_model().objects.create_user(username="reserved-challenge")
        self.owner = AccountOwnership.objects.create(
            user=self.user, organization=self.organization
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Student"
        )
        self.address = reserve_login_address(
            self.owner, kind="personal", email="Person@example.test"
        )
        self.session = SessionStore()
        self.session.create()

    def request(self, host="reserved-challenge-alpha.momentumteam.app", session=None):
        request = RequestFactory().post("/login/", HTTP_HOST=host)
        request.session = session if session is not None else self.session
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def issue(self, email="person@example.test", request=None, client_ip="192.0.2.1"):
        return issue_reserved_challenge(
            request or self.request(), email, client_ip=client_ip
        )

    def test_initial_unverified_address_receives_bound_hashed_challenge(self):
        issued = self.issue()
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(issued.recipient, "Person@example.test")
        self.assertEqual(challenge.address_id, self.address.pk)
        self.assertEqual(challenge.organization_id_snapshot, self.organization.pk)
        self.assertEqual(challenge.host, "reserved-challenge-alpha.momentumteam.app")
        self.assertEqual(
            challenge.code_digest,
            salted_hmac(
                "organizations.reserved_login_challenge.code",
                f"{issued.challenge_id}:{issued.code}",
                algorithm="sha256",
            ).hexdigest(),
        )
        self.assertEqual(
            challenge.session_digest,
            salted_hmac(
                "organizations.reserved_login_challenge.session",
                self.session.session_key,
                algorithm="sha256",
            ).hexdigest(),
        )
        self.assertEqual(challenge.identity_digest, _identity_digest(self.address))
        self.assertIsNone(self.address.verified_at)
        self.assertNotIn(issued.code, repr(issued))
        self.assertNotIn(issued.recipient, repr(issued))
        self.assertEqual(len(mail.outbox), 0)

    def test_digest_binds_address_identity_not_verification_timestamp(self):
        digest = _identity_digest(self.address)
        for field, value in (
            ("pk", self.address.pk + 100),
            ("ownership_id", self.owner.pk + 100),
            ("organization_id", self.other.pk),
            ("kind", "organization"),
            ("email", "OTHER@example.test"),
            ("email_key", "other@example.test"),
            ("is_replacement", True),
        ):
            with self.subTest(field=field):
                original = getattr(self.address, field)
                setattr(self.address, field, value)
                self.assertNotEqual(digest, _identity_digest(self.address))
                setattr(self.address, field, original)
        self.address.verified_at = timezone.now()
        self.assertEqual(digest, _identity_digest(self.address))

    def test_challenge_expires_in_ten_minutes(self):
        now = timezone.now()
        with patch(
            "organizations.reserved_login_challenge.timezone.now", return_value=now
        ):
            issued = self.issue()
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.expires_at, now + timedelta(minutes=10))
        self.assertEqual(challenge.attempts, 0)
        self.assertIsNone(challenge.consumed_at)

    def test_deleting_address_invalidates_reference_without_retargeting(self):
        issued = self.issue()
        self.address.delete()
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(challenge.address_id)

    def test_unknown_wrong_scope_and_pending_replacement_have_no_recipient(self):
        reserve_login_address(
            self.owner, kind="personal", email="new@example.test", replacement=True
        )
        for email, request in (
            ("missing@example.test", self.request()),
            ("new@example.test", self.request()),
            (
                "person@example.test",
                self.request("reserved-challenge-beta.momentumteam.app"),
            ),
        ):
            with self.subTest(email=email, host=request.get_host()):
                issued = self.issue(email, request)
                self.assertIsNone(issued.recipient)
                challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
                self.assertIsNone(challenge.address_id)
                self.assertTrue(challenge.identity_digest)

    def test_email_policy_and_inactive_accounts_prevent_delivery(self):
        mentor = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )
        self.assertIsNone(self.issue().recipient)
        mentor.is_active = False
        mentor.save(update_fields=["is_active"])
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertIsNone(self.issue().recipient)

    def test_inactive_membership_or_organization_prevents_delivery(self):
        for obj in (self.membership, self.organization):
            with self.subTest(model=obj.__class__.__name__):
                request = self.request()
                obj.is_active = False
                obj.save(update_fields=["is_active"])
                self.assertIsNone(self.issue(request=request).recipient)
                if obj == self.organization:
                    with self.assertRaises(PermissionDenied):
                        self.issue()
                obj.is_active = True
                obj.save(update_fields=["is_active"])

    def test_verified_current_address_can_receive_another_challenge(self):
        self.address.verified_at = timezone.now()
        self.address.save(update_fields=["verified_at"])
        self.assertEqual(self.issue().recipient, "Person@example.test")

    def test_legacy_identity_collision_does_not_issue_to_reserved_address(self):
        self.owner.login_email = "person@example.test"
        self.owner.login_email_key = "person@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        with self.assertLogs("organizations.reserved_login_lookup", level="WARNING"):
            issued = self.issue()
        self.assertIsNone(issued.recipient)
        self.assertIsNone(
            ReservedLoginChallenge.objects.get(pk=issued.challenge_id).address_id
        )

    def test_same_address_is_resolved_in_each_scope(self):
        other_user = get_user_model().objects.create_user(username="reserved-other")
        owner = AccountOwnership.objects.create(
            user=other_user, organization=self.other
        )
        UserOrganizationMembership.objects.create(
            user=other_user, organization=self.other, role="Student"
        )
        address = reserve_login_address(
            owner, kind="personal", email="PERSON@example.test"
        )
        issued = self.issue(
            request=self.request("reserved-challenge-beta.momentumteam.app")
        )
        self.assertEqual(issued.recipient, "PERSON@example.test")
        self.assertEqual(
            ReservedLoginChallenge.objects.get(pk=issued.challenge_id).address_id,
            address.pk,
        )

    def test_platform_scope_requires_platform_owned_superuser(self):
        user = get_user_model().objects.create_superuser(username="reserved-platform")
        owner = AccountOwnership.objects.create(user=user, organization=None)
        address = reserve_login_address(
            owner, kind="personal", email="person@example.test"
        )
        issued = self.issue(request=self.request("momentumteam.app"))
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.address_id, address.pk)
        self.assertIsNone(challenge.organization_id_snapshot)

    def test_missing_session_and_unknown_host_are_rejected(self):
        with self.assertRaises(PermissionDenied):
            self.issue(request=self.request(session=SessionStore()))
        with self.assertRaises(PermissionDenied):
            self.issue(request=self.request("unknown.example.test"))
        self.assertFalse(ReservedLoginChallenge.objects.exists())

    def test_existing_rate_limits_apply_to_known_and_unknown_addresses(self):
        for _ in range(5):
            self.issue("missing@example.test")
        with self.assertRaises(LoginRateLimitExceeded):
            self.issue("missing@example.test")
        self.assertEqual(ReservedLoginChallenge.objects.count(), 5)

    def test_rate_limit_is_shared_with_existing_login_challenges(self):
        for _ in range(4):
            consume_login_issue_limits("person@example.test", "192.0.2.1")
        self.assertIsNotNone(self.issue().recipient)
        with self.assertRaises(LoginRateLimitExceeded):
            self.issue()
        self.assertEqual(ReservedLoginChallenge.objects.count(), 1)
