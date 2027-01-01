from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase

from organizations.login_address_reservation import reserve_login_address
from organizations.login_identity import (
    find_organization_identity,
    find_platform_identity,
    normalize_login_email,
)
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.tests.identity_migration_helpers import legacy_identity_collisions


class ScopedLoginEmailTests(TransactionTestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="login-email-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", subdomain="login-email-beta"
        )

    def ownership(self, username, organization, email):
        user = get_user_model().objects.create_user(username=username)
        return AccountOwnership.objects.create(
            user=user,
            organization=organization,
            login_email=email,
            login_email_key=normalize_login_email(email) if email else None,
        )

    def test_same_address_is_allowed_in_different_tenants_and_platform(self):
        first = self.ownership("alpha-login", self.alpha, "shared@example.test")
        second = self.ownership("beta-login", self.beta, "shared@example.test")
        platform = self.ownership("platform-login", None, "shared@example.test")
        self.assertNotEqual(first.user_id, second.user_id)
        self.assertNotEqual(second.user_id, platform.user_id)

    def test_duplicate_login_email_in_same_organization_is_rejected(self):
        self.ownership("alpha-first", self.alpha, "same@example.test")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.ownership("alpha-second", self.alpha, "SAME@example.test")

    def test_duplicate_platform_login_email_is_rejected(self):
        self.ownership("platform-first", None, "same@example.test")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.ownership("platform-second", None, "same@example.test")

    def test_unassigned_emails_can_coexist_in_every_scope(self):
        self.ownership("no-email-one", self.alpha, None)
        self.ownership("no-email-two", self.alpha, None)
        self.ownership("no-email-three", None, None)
        self.ownership("no-email-four", None, None)

    def test_database_rejects_partial_and_noncanonical_identity(self):
        for index, (email, key) in enumerate(
            (
                ("", ""),
                ("mail@example.test", None),
                (None, "mail@example.test"),
                ("mail@example.test", " MIXED@example.test"),
                ("mail@example.test", "mixed@example.test "),
                ("mail@example.test", "MIXED@example.test"),
            )
        ):
            with self.subTest(email=email, key=key), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    user = get_user_model().objects.create_user(
                        username=f"invalid-{index}"
                    )
                    AccountOwnership.objects.create(
                        user=user,
                        organization=self.alpha,
                        login_email=email,
                        login_email_key=key,
                    )

    def test_original_delivery_address_is_not_casefolded(self):
        owner = self.ownership("unicode-login", self.alpha, "Straße@example.test")
        owner.refresh_from_db()
        self.assertEqual(owner.login_email, "Straße@example.test")
        self.assertEqual(owner.login_email_key, "strasse@example.test")

    def test_normalization_validates_and_casefolds_email(self):
        self.assertEqual(
            normalize_login_email("  Person@EXAMPLE.TEST  "), "person@example.test"
        )
        self.assertEqual(
            normalize_login_email("Straße@example.test"), "strasse@example.test"
        )
        for value in ("", "not-an-email", None, "a" * 250 + "@example.test"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                normalize_login_email(value)

    def test_unicode_whitespace_and_casefold_expansions_match_reservations(self):
        email = "\u2003Straße@example.test\u00a0"
        normalized = normalize_login_email(email)
        owner = self.ownership("unicode-whitespace-login", self.alpha, None)
        address = reserve_login_address(owner, kind="personal", email=email)

        self.assertEqual(normalized, "strasse@example.test")
        self.assertEqual(address.email_key, normalized)
        for invalid in ("person\n@example.test", "person\x00@example.test"):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                normalize_login_email(invalid)
            with self.subTest(reservation=invalid), self.assertRaises(ValidationError):
                reserve_login_address(owner, kind="organization", email=invalid)

    def test_lookup_uses_scoped_login_email_not_legacy_user_email(self):
        first = self.ownership("alpha-login", self.alpha, "shared@example.test")
        second = self.ownership("beta-login", self.beta, "shared@example.test")
        platform = self.ownership("platform-login", None, "shared@example.test")
        platform.user.is_superuser = True
        platform.user.save(update_fields=["is_superuser"])
        for owner in (first, second):
            UserOrganizationMembership.objects.create(
                user=owner.user, organization=owner.organization, role="Mentor"
            )
        first.user.email = "legacy@example.test"
        first.user.save(update_fields=["email"])
        self.assertEqual(
            find_organization_identity("SHARED@example.test", self.alpha), first.user
        )
        self.assertEqual(
            find_organization_identity("shared@example.test", self.beta), second.user
        )
        self.assertEqual(find_platform_identity("shared@example.test"), platform.user)
        self.assertIsNone(find_organization_identity("legacy@example.test", self.alpha))

    def test_lookup_denies_inactive_members_accounts_and_organizations(self):
        owner = self.ownership("alpha-login", self.alpha, "shared@example.test")
        membership = UserOrganizationMembership.objects.create(
            user=owner.user, organization=self.alpha, role="Mentor"
        )
        for target in (membership, owner.user, self.alpha):
            with self.subTest(target=target):
                target.is_active = False
                target.save(update_fields=["is_active"])
                self.assertIsNone(
                    find_organization_identity("shared@example.test", self.alpha)
                )
                target.is_active = True
                target.save(update_fields=["is_active"])

    @legacy_identity_collisions
    def test_reserved_identity_collisions_deny_legacy_lookup_in_same_scope(self):
        owner = self.ownership("alpha-login", self.alpha, "shared@example.test")
        UserOrganizationMembership.objects.create(
            user=owner.user, organization=self.alpha, role="Mentor"
        )
        other = self.ownership("inactive-owner", self.alpha, None)
        other.user.is_active = False
        other.user.save(update_fields=["is_active"])
        reserve_login_address(other, kind="personal", email="old@example.test")
        reserve_login_address(
            other, kind="personal", email="shared@example.test", replacement=True
        )
        with self.assertLogs("organizations.login_identity", level="WARNING") as logs:
            self.assertIsNone(
                find_organization_identity("SHARED@example.test", self.alpha)
            )
        self.assertNotIn("shared@example.test", " ".join(logs.output).lower())

    def test_reserved_identity_in_other_scope_does_not_block_legacy_lookup(self):
        owner = self.ownership("alpha-login", self.alpha, "shared@example.test")
        UserOrganizationMembership.objects.create(
            user=owner.user, organization=self.alpha, role="Mentor"
        )
        foreign = self.ownership("beta-owner", self.beta, None)
        platform = self.ownership("platform-owner", None, None)
        for other in (foreign, platform):
            reserve_login_address(other, kind="personal", email="shared@example.test")
        self.assertEqual(
            find_organization_identity("shared@example.test", self.alpha), owner.user
        )

    @legacy_identity_collisions
    def test_platform_legacy_lookup_denies_platform_reservation(self):
        owner = self.ownership("platform-login", None, "shared@example.test")
        owner.user.is_superuser = True
        owner.user.save(update_fields=["is_superuser"])
        reserve_login_address(owner, kind="personal", email="shared@example.test")
        with self.assertLogs("organizations.login_identity", level="WARNING"):
            self.assertIsNone(find_platform_identity("shared@example.test"))

    def test_lookup_never_selects_unassigned_or_wrong_scope_user(self):
        user = get_user_model().objects.create_superuser(
            username="unassigned", email="shared@example.test"
        )
        self.assertIsNone(find_platform_identity("shared@example.test"))
        with self.assertRaises(ValueError):
            find_organization_identity("shared@example.test", None)
        self.assertIsNone(find_organization_identity("shared@example.test", self.alpha))
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())

    def test_platform_and_tenant_superuser_rules_are_enforced(self):
        tenant = self.ownership("tenant-superuser", self.alpha, "tenant@example.test")
        tenant.user.is_superuser = True
        tenant.user.save(update_fields=["is_superuser"])
        UserOrganizationMembership.objects.create(
            user=tenant.user, organization=self.alpha, role="Mentor"
        )
        platform = self.ownership(
            "platform-nonsuperuser", None, "platform@example.test"
        )
        self.assertIsNone(find_organization_identity("tenant@example.test", self.alpha))
        self.assertIsNone(find_platform_identity("platform@example.test"))
        platform.user.is_superuser = True
        platform.user.is_active = False
        platform.user.save(update_fields=["is_superuser", "is_active"])
        self.assertIsNone(find_platform_identity("platform@example.test"))
