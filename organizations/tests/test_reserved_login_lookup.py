from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TransactionTestCase
from django.utils import timezone

from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.reserved_login_lookup import (
    find_organization_login_address,
    find_platform_login_address,
)
from organizations.tests.factories import create_organization
from organizations.tests.identity_migration_helpers import legacy_identity_collisions


class ReservedLoginLookupTests(TransactionTestCase):
    def setUp(self):
        self.alpha = create_organization(
            name="Alpha",
            subdomain="reserved-lookup-alpha",
            settings={
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        self.beta = Organization.objects.create(
            name="Beta", subdomain="reserved-lookup-beta"
        )
        self.owner = self.make_owner("first", self.alpha)
        self.membership = UserOrganizationMembership.objects.create(
            user=self.owner.user, organization=self.alpha, role="Student"
        )
        self.personal = reserve_login_address(
            self.owner, kind="personal", email="Person@example.test"
        )
        self.org_address = reserve_login_address(
            self.owner, kind="organization", email="Person@school.example"
        )

    def make_owner(self, name, organization, superuser=False):
        user = get_user_model().objects.create_user(
            username=name, is_superuser=superuser, email="legacy@example.test"
        )
        return AccountOwnership.objects.create(user=user, organization=organization)

    def test_both_current_addresses_match_unverified_or_verified(self):
        self.assertIsNone(self.personal.verified_at)
        self.assertEqual(
            find_organization_login_address(" PERSON@example.test ", self.alpha),
            self.personal,
        )
        self.org_address.verified_at = timezone.now()
        self.org_address.save(update_fields=["verified_at"])
        self.assertEqual(
            find_organization_login_address("person@SCHOOL.example", self.alpha),
            self.org_address,
        )
        self.assertIsNone(
            find_organization_login_address("legacy@example.test", self.alpha)
        )

    def test_pending_replacement_is_never_selected(self):
        reserve_login_address(
            self.owner, kind="personal", email="new@example.test", replacement=True
        )
        self.assertIsNone(
            find_organization_login_address("new@example.test", self.alpha)
        )
        self.assertEqual(
            find_organization_login_address("person@example.test", self.alpha),
            self.personal,
        )

    def test_organization_and_platform_are_separate(self):
        beta_owner = self.make_owner("beta", self.beta)
        UserOrganizationMembership.objects.create(
            user=beta_owner.user, organization=self.beta, role="Student"
        )
        beta_address = reserve_login_address(
            beta_owner, kind="personal", email="person@example.test"
        )
        platform_owner = self.make_owner("platform", None, superuser=True)
        platform_address = reserve_login_address(
            platform_owner, kind="personal", email="person@example.test"
        )
        self.assertEqual(
            find_organization_login_address("person@example.test", self.alpha),
            self.personal,
        )
        self.assertEqual(
            find_organization_login_address("person@example.test", self.beta),
            beta_address,
        )
        self.assertEqual(
            find_platform_login_address("person@example.test"), platform_address
        )

    def test_role_policy_uses_all_current_local_roles_and_settings(self):
        mentor = UserOrganizationMembership.objects.create(
            user=self.owner.user, organization=self.alpha, role="LeadMentor"
        )
        self.assertIsNone(
            find_organization_login_address("person@example.test", self.alpha)
        )
        self.assertEqual(
            find_organization_login_address("person@school.example", self.alpha),
            self.org_address,
        )
        mentor.is_active = False
        mentor.save(update_fields=["is_active"])
        self.assertEqual(
            find_organization_login_address("person@example.test", self.alpha),
            self.personal,
        )

    def test_account_membership_and_organization_must_be_active(self):
        for obj in (self.owner.user, self.membership, self.alpha):
            with self.subTest(model=obj.__class__.__name__):
                obj.is_active = False
                obj.save(update_fields=["is_active"])
                self.assertIsNone(
                    find_organization_login_address("person@example.test", self.alpha)
                )
                obj.is_active = True
                obj.save(update_fields=["is_active"])
        self.owner.user.is_superuser = True
        self.owner.user.save(update_fields=["is_superuser"])
        self.assertIsNone(
            find_organization_login_address("person@example.test", self.alpha)
        )

    def test_platform_requires_active_superuser(self):
        owner = self.make_owner("platform", None)
        reserve_login_address(owner, kind="personal", email="platform@example.test")
        self.assertIsNone(find_platform_login_address("platform@example.test"))
        owner.user.is_superuser = True
        owner.user.save(update_fields=["is_superuser"])
        self.assertIsNotNone(find_platform_login_address("platform@example.test"))
        owner.user.is_active = False
        owner.user.save(update_fields=["is_active"])
        self.assertIsNone(find_platform_login_address("platform@example.test"))

    def test_owner_scope_mismatch_denies_both_scopes(self):
        AccountOwnership.objects.filter(pk=self.owner.pk).update(organization=self.beta)
        with self.assertLogs(
            "organizations.reserved_login_lookup", level="WARNING"
        ) as logs:
            self.assertIsNone(
                find_organization_login_address("person@example.test", self.alpha)
            )
        self.assertNotIn("person@example.test", " ".join(logs.output).lower())
        self.assertIsNone(
            find_organization_login_address("person@example.test", self.beta)
        )

    def test_inconsistent_address_is_denied_without_logging_email(self):
        for email in ("wrong@example.test", "invalid", " Person@example.test "):
            with self.subTest(email=email):
                ScopedLoginAddress.objects.filter(pk=self.personal.pk).update(
                    email=email
                )
                with self.assertLogs(
                    "organizations.reserved_login_lookup", level="WARNING"
                ) as logs:
                    self.assertIsNone(
                        find_organization_login_address(
                            "person@example.test", self.alpha
                        )
                    )
                self.assertNotIn(email.strip().lower(), " ".join(logs.output).lower())

    @legacy_identity_collisions
    def test_legacy_identity_collision_is_denied_even_for_same_owner(self):
        self.owner.login_email = "person@example.test"
        self.owner.login_email_key = "person@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        with self.assertLogs(
            "organizations.reserved_login_lookup", level="WARNING"
        ) as logs:
            self.assertIsNone(
                find_organization_login_address("person@example.test", self.alpha)
            )
        self.assertNotIn("person@example.test", " ".join(logs.output).lower())

    @legacy_identity_collisions
    def test_inactive_different_owner_legacy_collision_is_denied(self):
        other = self.make_owner("legacy-owner", self.alpha)
        other.user.is_active = False
        other.user.save(update_fields=["is_active"])
        other.login_email = "person@example.test"
        other.login_email_key = "person@example.test"
        other.save(update_fields=["login_email", "login_email_key"])
        with self.assertLogs("organizations.reserved_login_lookup", level="WARNING"):
            self.assertIsNone(
                find_organization_login_address("person@example.test", self.alpha)
            )

    @legacy_identity_collisions
    def test_platform_legacy_collision_does_not_affect_tenant(self):
        platform = self.make_owner("platform-legacy", None, superuser=True)
        platform.login_email = "person@example.test"
        platform.login_email_key = "person@example.test"
        platform.save(update_fields=["login_email", "login_email_key"])
        self.assertEqual(
            find_organization_login_address("person@example.test", self.alpha),
            self.personal,
        )
        reserved_platform = self.make_owner("platform-reserved", None, superuser=True)
        reserve_login_address(
            reserved_platform, kind="personal", email="person@example.test"
        )
        with self.assertLogs("organizations.reserved_login_lookup", level="WARNING"):
            self.assertIsNone(find_platform_login_address("person@example.test"))

    def test_changed_reservation_no_longer_matches_old_address(self):
        ScopedLoginAddress.objects.filter(pk=self.personal.pk).update(
            email="changed@example.test", email_key="changed@example.test"
        )
        self.assertIsNone(
            find_organization_login_address("person@example.test", self.alpha)
        )
        self.assertEqual(
            find_organization_login_address("changed@example.test", self.alpha).pk,
            self.personal.pk,
        )

    def test_foreign_legacy_identity_does_not_block_local_reservation(self):
        foreign = self.make_owner("foreign", self.beta)
        foreign.login_email = "person@example.test"
        foreign.login_email_key = "person@example.test"
        foreign.save(update_fields=["login_email", "login_email_key"])
        self.assertEqual(
            find_organization_login_address("person@example.test", self.alpha),
            self.personal,
        )

    def test_invalid_scope_and_address_are_rejected(self):
        for org in (None, Organization(name="Unsaved")):
            with self.subTest(org=org), self.assertRaises(ValueError):
                find_organization_login_address("person@example.test", org)
        with self.assertRaises(ValidationError):
            find_organization_login_address("not-an-email", self.alpha)
        with self.assertRaises(ValidationError):
            find_platform_login_address(None)
