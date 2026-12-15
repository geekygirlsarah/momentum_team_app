from datetime import timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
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
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.reserved_login_challenge import (
    _identity_digest,
    activate_reserved_challenge,
    issue_reserved_challenge,
    verify_reserved_challenge,
)
from organizations.reserved_login_lookup import find_organization_login_address
from organizations.tests.identity_migration_helpers import legacy_identity_collisions


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "unknown.example.test"],
)
class ReservedLoginChallengeIssuanceTests(TransactionTestCase):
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

    def issue(
        self,
        email="person@example.test",
        request=None,
        client_ip="192.0.2.1",
        replacement=False,
    ):
        return issue_reserved_challenge(
            request or self.request(),
            email,
            client_ip=client_ip,
            replacement=replacement,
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
        self.assertEqual(
            challenge.identity_digest,
            _identity_digest(self.address, user_id=self.user.pk),
        )
        self.assertIsNone(self.address.verified_at)
        self.assertNotIn(issued.code, repr(issued))
        self.assertNotIn(issued.recipient, repr(issued))
        self.assertEqual(len(mail.outbox), 0)

    def test_digest_binds_address_identity_not_verification_timestamp(self):
        digest = _identity_digest(self.address, user_id=self.user.pk)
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
                self.assertNotEqual(
                    digest, _identity_digest(self.address, user_id=self.user.pk)
                )
                setattr(self.address, field, original)
        self.address.verified_at = timezone.now()
        self.assertEqual(digest, _identity_digest(self.address, user_id=self.user.pk))
        self.assertNotEqual(
            digest, _identity_digest(self.address, user_id=self.user.pk + 100)
        )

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

    @legacy_identity_collisions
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

    def test_correct_code_is_single_use_without_verifying_the_address(self):
        issued = self.issue()
        result = verify_reserved_challenge(
            self.request(), issued.challenge_id, issued.code
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.address_id, self.address.pk)
        self.assertEqual(result.ownership_id, self.owner.pk)
        self.assertNotIn(self.address.email, repr(result))
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.attempts, 1)
        self.assertIsNotNone(challenge.consumed_at)
        self.address.refresh_from_db()
        self.assertIsNone(self.address.verified_at)
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_incorrect_codes_are_counted_and_last_attempt_may_succeed(self):
        issued = self.issue()
        wrong = "000000" if issued.code != "000000" else "111111"
        for _ in range(4):
            self.assertIsNone(
                verify_reserved_challenge(self.request(), issued.challenge_id, wrong)
            )
        self.assertIsNotNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        issued = self.issue()
        wrong = "000000" if issued.code != "000000" else "111111"
        for _ in range(5):
            self.assertIsNone(
                verify_reserved_challenge(self.request(), issued.challenge_id, wrong)
            )
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.attempts, 5)
        self.assertIsNone(challenge.consumed_at)

    def test_expired_unknown_malformed_and_wrong_scope_codes_are_denied(self):
        issued = self.issue()
        other_session = SessionStore()
        other_session.create()
        for request in (
            self.request("reserved-challenge-beta.momentumteam.app"),
            self.request("momentumteam.app"),
            self.request("unknown.example.test"),
            self.request(session=other_session),
        ):
            with self.subTest(host=request.get_host()):
                self.assertIsNone(
                    verify_reserved_challenge(request, issued.challenge_id, issued.code)
                )
        self.assertEqual(
            ReservedLoginChallenge.objects.get(pk=issued.challenge_id).attempts, 0
        )
        for code in (None, "\uff11\uff12\uff13\uff14\uff15\uff16", "12345", "1234567"):
            self.assertIsNone(
                verify_reserved_challenge(self.request(), issued.challenge_id, code)
            )
        self.assertIsNone(
            verify_reserved_challenge(self.request(), "bad-id", issued.code)
        )
        ReservedLoginChallenge.objects.filter(pk=issued.challenge_id).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        unknown = self.issue("unknown@example.test")
        self.assertIsNone(
            verify_reserved_challenge(
                self.request(), unknown.challenge_id, unknown.code
            )
        )

    @patch("organizations.login_rate_limit.EMAIL_LIMIT", 20)
    def test_changed_identity_or_eligibility_denies_code(self):
        changes = (
            ("email", self.address, "email", "changed@example.test"),
            ("key", self.address, "email_key", "changed@example.test"),
            ("replacement", self.address, "is_replacement", True),
            ("owner", self.owner, "organization", self.other),
            ("account", self.user, "is_active", False),
            ("membership", self.membership, "is_active", False),
            ("organization", self.organization, "is_active", False),
        )
        for index, (label, obj, field, value) in enumerate(changes):
            with self.subTest(change=label):
                request = self.request()
                issued = self.issue(request=request, client_ip=f"192.0.2.{index + 2}")
                original = getattr(obj, field)
                setattr(obj, field, value)
                obj.save(update_fields=[field])
                self.assertIsNone(
                    verify_reserved_challenge(request, issued.challenge_id, issued.code)
                )
                setattr(obj, field, original)
                obj.save(update_fields=[field])

    @legacy_identity_collisions
    def test_role_change_or_legacy_collision_invalidates_challenge(self):
        issued = self.issue()
        mentor = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        mentor.is_active = False
        mentor.save(update_fields=["is_active"])
        self.owner.login_email = self.address.email
        self.owner.login_email_key = self.address.email_key
        self.owner.save(update_fields=["login_email", "login_email_key"])
        with self.assertLogs("organizations.reserved_login_lookup", level="WARNING"):
            self.assertIsNone(
                verify_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            )

    def test_owner_reassigned_to_another_eligible_user_invalidates_code(self):
        issued = self.issue()
        other_user = get_user_model().objects.create_user(username="other-owner")
        UserOrganizationMembership.objects.create(
            user=other_user, organization=self.organization, role="Student"
        )
        self.owner.user = other_user
        self.owner.save(update_fields=["user"])
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_session_rotation_and_deleted_address_invalidate_code(self):
        issued = self.issue()
        self.session.cycle_key()
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        issued = self.issue()
        self.address.delete()
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )

    def test_platform_challenge_cannot_be_used_on_tenant(self):
        user = get_user_model().objects.create_superuser(username="verify-platform")
        owner = AccountOwnership.objects.create(user=user, organization=None)
        address = reserve_login_address(
            owner, kind="personal", email="person@example.test"
        )
        platform = self.request("momentumteam.app")
        issued = self.issue(request=platform)
        self.assertIsNone(
            verify_reserved_challenge(self.request(), issued.challenge_id, issued.code)
        )
        result = verify_reserved_challenge(platform, issued.challenge_id, issued.code)
        self.assertEqual(result.address_id, address.pk)

    def test_activation_verifies_initial_address_and_audits(self):
        issued = self.issue()
        activated = activate_reserved_challenge(
            self.request(), issued.challenge_id, issued.code
        )
        self.assertEqual(activated.pk, self.address.pk)
        self.assertFalse(activated.is_replacement)
        self.assertIsNotNone(activated.verified_at)
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
                resource_id=str(self.address.pk),
            ).exists()
        )
        self.assertIsNone(
            activate_reserved_challenge(
                self.request(), issued.challenge_id, issued.code
            )
        )

    def test_activation_promotes_replacement_and_audits(self):
        self.address.verified_at = timezone.now()
        self.address.save(update_fields=["verified_at"])
        replacement = reserve_login_address(
            self.owner,
            kind="personal",
            email="new@example.test",
            replacement=True,
        )
        issued = self.issue(
            "new@example.test",
            replacement=True,
            client_ip="192.0.2.9",
        )
        with self.assertLogs("audit", level="INFO") as logs:
            activated = activate_reserved_challenge(
                self.request(), issued.challenge_id, issued.code
            )
        self.assertEqual(activated.pk, replacement.pk)
        self.assertFalse(activated.is_replacement)
        self.assertIsNotNone(activated.verified_at)
        self.assertFalse(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.LOGIN_ADDRESS_REPLACED,
                resource_id=str(replacement.pk),
            ).exists()
        )
        audit = AuditLog.objects.get(
            event=AuditEvent.LOGIN_ADDRESS_REPLACED, resource_id=str(replacement.pk)
        )
        detail = LoginAddressAuditDetail.objects.get(audit_log=audit)
        self.assertEqual(detail.old_address, "Person@example.test")
        self.assertEqual(detail.new_address, "new@example.test")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT old_address, new_address FROM audit_loginaddressauditdetail "
                "WHERE id = %s",
                [detail.pk],
            )
            stored_old, stored_new = cursor.fetchone()
        self.assertNotIn("Person@example.test", stored_old)
        self.assertNotIn("new@example.test", stored_new)
        self.assertNotIn("Person@example.test", " ".join(logs.output))
        self.assertNotIn("new@example.test", " ".join(logs.output))

    def test_replacement_rolls_back_when_encrypted_history_write_fails(self):
        replacement = reserve_login_address(
            self.owner,
            kind="personal",
            email="new@example.test",
            replacement=True,
        )
        issued = self.issue("new@example.test", replacement=True)
        with patch(
            "organizations.reserved_login_challenge.LoginAddressAuditDetail.objects.create",
            side_effect=RuntimeError("history unavailable"),
        ):
            with self.assertRaisesMessage(RuntimeError, "history unavailable"):
                activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
        self.assertTrue(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())
        replacement.refresh_from_db()
        self.assertTrue(replacement.is_replacement)
        self.assertIsNone(replacement.verified_at)
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(challenge.consumed_at)
        self.assertEqual(challenge.attempts, 1)
        self.assertFalse(
            AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_REPLACED).exists()
        )

    def test_verified_replacement_releases_old_address_without_admin_action(self):
        reserve_login_address(
            self.owner,
            kind="personal",
            email="new@example.test",
            replacement=True,
        )
        issued = self.issue("new@example.test", replacement=True)
        other_user = get_user_model().objects.create_user(username="next-owner")
        other_owner = AccountOwnership.objects.create(
            user=other_user, organization=self.organization
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            reserve_login_address(
                other_owner, kind="personal", email=self.address.email
            )

        self.assertIsNotNone(
            activate_reserved_challenge(
                self.request(), issued.challenge_id, issued.code
            )
        )
        reused = reserve_login_address(
            other_owner, kind="personal", email=self.address.email
        )
        self.assertEqual(reused.ownership_id, other_owner.pk)
        self.assertIsNone(reused.verified_at)

    @legacy_identity_collisions
    def test_replacement_does_not_reactivate_overlapping_legacy_identity(self):
        self.owner.login_email = self.address.email
        self.owner.login_email_key = self.address.email_key
        self.owner.save(update_fields=["login_email", "login_email_key"])
        replacement = reserve_login_address(
            self.owner, kind="personal", email="new@example.test", replacement=True
        )
        issued = self.issue("new@example.test", replacement=True)
        with self.assertLogs(
            "organizations.reserved_login_challenge", level="WARNING"
        ) as logs:
            self.assertIsNone(
                activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            )
        self.assertNotIn(self.address.email.lower(), " ".join(logs.output).lower())
        self.assertTrue(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())
        replacement.refresh_from_db()
        self.assertTrue(replacement.is_replacement)
        self.assertIsNone(replacement.verified_at)
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(challenge.consumed_at)
        self.assertFalse(
            AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_REPLACED).exists()
        )

    def test_foreign_legacy_identity_does_not_block_replacement(self):
        other_user = get_user_model().objects.create_user(username="foreign-legacy")
        AccountOwnership.objects.create(
            user=other_user,
            organization=self.other,
            login_email=self.address.email,
            login_email_key=self.address.email_key,
        )
        replacement = reserve_login_address(
            self.owner, kind="personal", email="new@example.test", replacement=True
        )
        issued = self.issue("new@example.test", replacement=True)
        activated = activate_reserved_challenge(
            self.request(), issued.challenge_id, issued.code
        )
        self.assertEqual(activated.pk, replacement.pk)
        self.assertFalse(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())

    @legacy_identity_collisions
    def test_inactive_other_owner_legacy_identity_blocks_replacement(self):
        other_user = get_user_model().objects.create_user(
            username="inactive-legacy", is_active=False
        )
        AccountOwnership.objects.create(
            user=other_user,
            organization=self.organization,
            login_email=self.address.email,
            login_email_key=self.address.email_key,
        )
        reserve_login_address(
            self.owner, kind="personal", email="new@example.test", replacement=True
        )
        issued = self.issue("new@example.test", replacement=True)
        with self.assertLogs("organizations.reserved_login_challenge", level="WARNING"):
            self.assertIsNone(
                activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            )
        self.assertTrue(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())
        self.assertIsNone(
            ReservedLoginChallenge.objects.get(pk=issued.challenge_id).consumed_at
        )

    def test_activation_rolls_back_address_and_challenge_when_audit_fails(self):
        issued = self.issue()
        with patch(
            "organizations.reserved_login_challenge.log_event", return_value=None
        ):
            with self.assertRaises(RuntimeError):
                activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
        self.address.refresh_from_db()
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertIsNone(self.address.verified_at)
        self.assertIsNone(challenge.consumed_at)
        self.assertEqual(challenge.attempts, 1)

    def test_expiry_during_replacement_does_not_change_addresses_or_audit(self):
        replacement = reserve_login_address(
            self.owner,
            kind="personal",
            email="new@example.test",
            replacement=True,
        )
        issued = self.issue("new@example.test", replacement=True)

        def expire_after_lookup(*args, **kwargs):
            candidate = find_organization_login_address(*args, **kwargs)
            ReservedLoginChallenge.objects.filter(pk=issued.challenge_id).update(
                expires_at=timezone.now()
            )
            return candidate

        with patch(
            "organizations.reserved_login_challenge.find_organization_login_address",
            side_effect=expire_after_lookup,
        ):
            self.assertIsNone(
                activate_reserved_challenge(
                    self.request(), issued.challenge_id, issued.code
                )
            )

        self.assertTrue(ScopedLoginAddress.objects.filter(pk=self.address.pk).exists())
        replacement.refresh_from_db()
        self.assertTrue(replacement.is_replacement)
        self.assertIsNone(replacement.verified_at)
        challenge = ReservedLoginChallenge.objects.get(pk=issued.challenge_id)
        self.assertEqual(challenge.attempts, 1)
        self.assertIsNone(challenge.consumed_at)
        self.assertFalse(
            AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_REPLACED).exists()
        )

    def test_replacement_issuance_requires_explicit_mode(self):
        self.address.verified_at = timezone.now()
        self.address.save(update_fields=["verified_at"])
        reserve_login_address(
            self.owner,
            kind="personal",
            email="new@example.test",
            replacement=True,
        )
        self.assertIsNone(self.issue("new@example.test").recipient)
        self.assertIsNotNone(
            self.issue(
                "new@example.test",
                replacement=True,
                client_ip="192.0.2.8",
            ).recipient
        )
