from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from organizations.models import AccountOwnership, Organization


class AccountOwnershipTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ownership-user")
        self.organization = Organization.objects.create(
            name="Ownership Organization", slug="ownership-org"
        )

    def test_account_can_have_one_organization_owner(self):
        ownership = AccountOwnership.objects.create(
            user=self.user, organization=self.organization
        )
        self.assertEqual(self.user.account_ownership, ownership)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AccountOwnership.objects.create(user=self.user, organization=None)

    def test_platform_ownership_is_explicit(self):
        ownership = AccountOwnership.objects.create(user=self.user, organization=None)
        self.assertIsNone(ownership.organization)
        self.assertTrue(
            AccountOwnership.objects.filter(
                user=self.user, organization__isnull=True
            ).exists()
        )

    def test_organization_cannot_be_deleted_while_accounts_are_owned(self):
        AccountOwnership.objects.create(user=self.user, organization=self.organization)
        with self.assertRaises(ProtectedError):
            self.organization.delete()

    def test_accounts_without_ownership_remain_unassigned(self):
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_separate_organizations_can_own_accounts_with_same_email(self):
        first = get_user_model().objects.create_user(
            username="tenant-one", email="shared@example.test"
        )
        second = get_user_model().objects.create_user(
            username="tenant-two", email="shared@example.test"
        )
        other_org = Organization.objects.create(
            name="Other Organization", slug="ownership-other"
        )
        AccountOwnership.objects.create(user=first, organization=self.organization)
        AccountOwnership.objects.create(user=second, organization=other_org)
        self.assertEqual(first.account_ownership.organization, self.organization)
        self.assertEqual(second.account_ownership.organization, other_org)
