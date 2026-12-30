from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TransactionTestCase

from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationLoginIdentityClaim,
    PlatformLoginIdentityClaim,
    ScopedLoginAddress,
)


class LoginIdentityClaimTests(TransactionTestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(name="Alpha", subdomain="claim-alpha")
        self.beta = Organization.objects.create(name="Beta", subdomain="claim-beta")
        self.first = self.owner("claim-first", self.alpha)
        self.second = self.owner("claim-second", self.alpha)

    def owner(self, username, organization):
        user = get_user_model().objects.create_user(username=username)
        return AccountOwnership.objects.create(user=user, organization=organization)

    def test_legacy_and_reserved_collisions_are_rejected_in_both_orders(self):
        address = reserve_login_address(
            self.first, kind="personal", email="shared@example.test"
        )
        with self.assertRaises(IntegrityError) as error:
            with transaction.atomic():
                AccountOwnership.objects.filter(pk=self.second.pk).update(
                    login_email="shared@example.test",
                    login_email_key="shared@example.test",
                )
        self.assertNotIn("shared@example.test", str(error.exception))
        address.delete()
        AccountOwnership.objects.filter(pk=self.second.pk).update(
            login_email="shared@example.test", login_email_key="shared@example.test"
        )
        with self.assertRaises(IntegrityError) as error:
            with transaction.atomic():
                reserve_login_address(
                    self.first, kind="personal", email="shared@example.test"
                )
        self.assertNotIn("shared@example.test", str(error.exception))

    def test_foreign_and_platform_scopes_can_use_the_same_key(self):
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="shared@example.test", login_email_key="shared@example.test"
        )
        foreign = self.owner("claim-foreign", self.beta)
        platform = self.owner("claim-platform", None)
        for owner in (foreign, platform):
            reserve_login_address(owner, kind="personal", email="shared@example.test")
        self.assertEqual(OrganizationLoginIdentityClaim.objects.count(), 2)
        self.assertEqual(PlatformLoginIdentityClaim.objects.count(), 1)
        self.assertEqual(
            OrganizationLoginIdentityClaim.objects.for_organization(self.alpha).count(),
            1,
        )
        self.assertEqual(
            OrganizationLoginIdentityClaim.objects.for_organization(self.beta).count(),
            1,
        )

    def test_pending_replacement_cannot_overlap_own_legacy_identity(self):
        reserve_login_address(self.first, kind="personal", email="old@example.test")
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="pending@example.test", login_email_key="pending@example.test"
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                reserve_login_address(
                    self.first,
                    kind="personal",
                    email="pending@example.test",
                    replacement=True,
                )
        self.assertEqual(
            ScopedLoginAddress.objects.filter(ownership=self.first).count(), 1
        )

    def test_scope_changes_cannot_introduce_a_collision(self):
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="shared@example.test", login_email_key="shared@example.test"
        )
        foreign = self.owner("claim-scope-change", self.beta)
        address = reserve_login_address(
            foreign, kind="personal", email="shared@example.test"
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ScopedLoginAddress.objects.filter(pk=address.pk).update(
                    organization=self.alpha
                )
        address.refresh_from_db()
        self.assertEqual(address.organization_id, self.beta.pk)
        self.assertEqual(address.organization_claim.organization_id, self.beta.pk)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AccountOwnership.objects.filter(pk=self.first.pk).update(
                    organization=self.beta
                )
        self.first.refresh_from_db()
        self.assertEqual(self.first.organization_id, self.alpha.pk)
        self.assertEqual(self.first.organization_claim.organization_id, self.alpha.pk)

    def test_scope_move_changes_claim_table_and_releases_old_scope(self):
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="shared@example.test", login_email_key="shared@example.test"
        )
        self.first.refresh_from_db()
        original_claim_id = self.first.organization_claim_id
        AccountOwnership.objects.filter(pk=self.first.pk).update(organization=None)
        self.first.refresh_from_db()
        self.assertIsNone(self.first.organization_claim_id)
        self.assertEqual(self.first.platform_claim.email_key, "shared@example.test")
        self.assertFalse(
            OrganizationLoginIdentityClaim.objects.filter(pk=original_claim_id).exists()
        )
        reserve_login_address(self.second, kind="personal", email="shared@example.test")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AccountOwnership.objects.filter(pk=self.first.pk).update(
                    organization=self.alpha
                )
        self.first.refresh_from_db()
        self.assertIsNone(self.first.organization_id)
        self.assertIsNotNone(self.first.platform_claim_id)

    def test_bulk_create_cannot_bypass_claim_enforcement(self):
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="shared@example.test", login_email_key="shared@example.test"
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ScopedLoginAddress.objects.bulk_create(
                    [
                        ScopedLoginAddress(
                            ownership=self.second,
                            organization=self.alpha,
                            kind="personal",
                            email="shared@example.test",
                            email_key="shared@example.test",
                        )
                    ]
                )
        self.assertFalse(
            ScopedLoginAddress.objects.filter(ownership=self.second).exists()
        )

    def test_updates_and_deletes_release_claims_and_roll_back_together(self):
        address = reserve_login_address(
            self.first, kind="personal", email="old@example.test"
        )
        with self.assertRaisesMessage(RuntimeError, "rollback"):
            with transaction.atomic():
                ScopedLoginAddress.objects.filter(pk=address.pk).update(
                    email="new@example.test", email_key="new@example.test"
                )
                raise RuntimeError("rollback")
        address.refresh_from_db()
        self.assertEqual(address.email_key, "old@example.test")
        self.assertEqual(address.organization_claim.email_key, "old@example.test")
        ScopedLoginAddress.objects.filter(pk=address.pk).update(
            email="new@example.test", email_key="new@example.test"
        )
        reserve_login_address(self.second, kind="personal", email="old@example.test")
        address.refresh_from_db()
        self.assertEqual(address.organization_claim.email_key, "new@example.test")
        address.delete()
        self.assertFalse(
            OrganizationLoginIdentityClaim.objects.filter(
                email_key="new@example.test"
            ).exists()
        )

    def test_claim_cannot_be_removed_or_modified_while_source_exists(self):
        address = reserve_login_address(
            self.first, kind="personal", email="protected@example.test"
        )
        address.refresh_from_db()
        claim_id = address.organization_claim_id
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                OrganizationLoginIdentityClaim.objects.filter(pk=claim_id).update(
                    email_key="changed@example.test"
                )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM organizations_organizationloginidentityclaim WHERE id = %s",
                        [claim_id],
                    )
        self.assertTrue(
            OrganizationLoginIdentityClaim.objects.filter(pk=claim_id).exists()
        )
        ScopedLoginAddress.objects.filter(pk=address.pk).update(
            organization_claim_id=None
        )
        address.refresh_from_db()
        self.assertEqual(address.organization_claim_id, claim_id)

    def test_forged_claim_without_matching_source_is_rejected(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                OrganizationLoginIdentityClaim.objects.create(
                    source="legacy",
                    source_id=self.first.pk,
                    organization=self.alpha,
                    email_key="invented@example.test",
                )
        self.assertFalse(OrganizationLoginIdentityClaim.objects.exists())

    def test_clearing_legacy_key_releases_claim(self):
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email="released@example.test",
            login_email_key="released@example.test",
        )
        AccountOwnership.objects.filter(pk=self.first.pk).update(
            login_email=None, login_email_key=None
        )
        self.first.refresh_from_db()
        self.assertIsNone(self.first.organization_claim_id)
        reserve_login_address(
            self.second, kind="personal", email="released@example.test"
        )

    def test_platform_claim_cannot_be_removed_or_detached(self):
        platform = self.owner("claim-protected-platform", None)
        address = reserve_login_address(
            platform, kind="personal", email="platform@example.test"
        )
        address.refresh_from_db()
        claim_id = address.platform_claim_id
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM organizations_platformloginidentityclaim WHERE id = %s",
                        [claim_id],
                    )
        ScopedLoginAddress.objects.filter(pk=address.pk).update(platform_claim_id=None)
        address.refresh_from_db()
        self.assertEqual(address.platform_claim_id, claim_id)

    def test_stale_model_save_does_not_clear_claim(self):
        self.first.login_email = "first@example.test"
        self.first.login_email_key = "first@example.test"
        self.first.save()
        self.first.save()
        self.first.refresh_from_db()
        self.assertEqual(self.first.organization_claim.email_key, "first@example.test")

    def test_stale_model_save_can_change_a_claimed_address(self):
        self.first.login_email = "first@example.test"
        self.first.login_email_key = "first@example.test"
        self.first.save()
        self.first.login_email = "changed@example.test"
        self.first.login_email_key = "changed@example.test"
        self.first.save()
        self.first.refresh_from_db()
        self.assertEqual(
            self.first.organization_claim.email_key, "changed@example.test"
        )

        address = reserve_login_address(
            self.second, kind="personal", email="old@example.test"
        )
        address.email = "new@example.test"
        address.email_key = "new@example.test"
        address.save()
        address.refresh_from_db()
        self.assertEqual(address.organization_claim.email_key, "new@example.test")
