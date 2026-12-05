from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.test import TestCase

from organizations.account_lookup import (
    find_organization_login_account,
    find_platform_login_account,
)
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)

User = get_user_model()


class AccountLookupTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(name="Alpha", slug="lookup-alpha")
        self.beta = Organization.objects.create(name="Beta", slug="lookup-beta")
        self.first = self.create_tenant_user("first", self.alpha)
        self.second = self.create_tenant_user("second", self.beta)
        self.platform = User.objects.create_superuser(
            username="platform", email="shared@example.test"
        )
        AccountOwnership.objects.create(user=self.platform, organization=None)

    def create_tenant_user(self, username, organization):
        user = User.objects.create_user(username=username, email="shared@example.test")
        AccountOwnership.objects.create(user=user, organization=organization)
        UserOrganizationMembership.objects.create(
            user=user, organization=organization, role="Mentor"
        )
        return user

    def test_selects_account_by_explicit_organization_or_platform(self):
        self.assertEqual(
            find_organization_login_account("SHARED@example.test", self.alpha),
            self.first,
        )
        self.assertEqual(
            find_organization_login_account("shared@example.test", self.beta),
            self.second,
        )
        self.assertEqual(
            find_platform_login_account("shared@example.test"), self.platform
        )

    def test_missing_organization_does_not_select_platform_account(self):
        with self.assertRaises(ValueError):
            find_organization_login_account("shared@example.test", None)
        with self.assertRaises(ValueError):
            find_organization_login_account(
                "shared@example.test", Organization(name="Unsaved")
            )

    def test_verified_alias_is_scoped_and_unverified_alias_is_not_used(self):
        EmailAddress.objects.create(
            user=self.first, email="alias@example.test", verified=True
        )
        EmailAddress.objects.create(
            user=self.second, email="unverified@example.test", verified=False
        )
        self.assertEqual(
            find_organization_login_account("ALIAS@example.test", self.alpha),
            self.first,
        )
        self.assertIsNone(
            find_organization_login_account("alias@example.test", self.beta)
        )
        self.assertIsNone(
            find_organization_login_account("unverified@example.test", self.beta)
        )

    def test_duplicate_matches_fail_closed_even_with_a_verified_alias(self):
        other = self.create_tenant_user("duplicate", self.alpha)
        EmailAddress.objects.create(
            user=other, email="shared@example.test", verified=True
        )
        with self.assertLogs("organizations.account_lookup", level="WARNING") as logs:
            self.assertIsNone(
                find_organization_login_account("shared@example.test", self.alpha)
            )
        self.assertNotIn("shared@example.test", " ".join(logs.output))

    def test_unassigned_inactive_or_nonmember_accounts_are_not_selected(self):
        User.objects.create_user(username="unassigned", email="missing@example.test")
        self.assertIsNone(
            find_organization_login_account("missing@example.test", self.alpha)
        )
        self.first.is_active = False
        self.first.save(update_fields=["is_active"])
        self.assertIsNone(
            find_organization_login_account("shared@example.test", self.alpha)
        )
        self.first.is_active = True
        self.first.save(update_fields=["is_active"])
        UserOrganizationMembership.objects.filter(user=self.first).update(
            is_active=False
        )
        self.assertIsNone(
            find_organization_login_account("shared@example.test", self.alpha)
        )
        UserOrganizationMembership.objects.filter(user=self.first).update(
            is_active=True
        )
        self.alpha.is_active = False
        self.alpha.save(update_fields=["is_active"])
        self.assertIsNone(
            find_organization_login_account("shared@example.test", self.alpha)
        )

    def test_only_active_platform_superusers_are_selected_on_platform(self):
        self.platform.is_superuser = False
        self.platform.save(update_fields=["is_superuser"])
        self.assertIsNone(find_platform_login_account("shared@example.test"))
        self.platform.is_superuser = True
        self.platform.is_active = False
        self.platform.save(update_fields=["is_superuser", "is_active"])
        self.assertIsNone(find_platform_login_account("shared@example.test"))

    def test_unassigned_superuser_does_not_count_as_platform_owned(self):
        User.objects.create_superuser(
            username="unassigned-admin", email="unassigned-admin@example.test"
        )
        self.assertIsNone(find_platform_login_account("unassigned-admin@example.test"))

    def test_rejects_empty_email(self):
        with self.assertRaises(ValueError):
            find_organization_login_account(" ", self.alpha)
        with self.assertRaises(ValueError):
            find_platform_login_account("")

    def test_tenant_owned_superuser_is_not_a_tenant_login(self):
        self.first.is_superuser = True
        self.first.save(update_fields=["is_superuser"])
        self.assertIsNone(
            find_organization_login_account("shared@example.test", self.alpha)
        )
        self.assertEqual(
            find_platform_login_account("shared@example.test"), self.platform
        )
