from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from organizations.login_address_reservation import reserve_login_address
from organizations.models import AccountOwnership, Organization, ScopedLoginAddress


class LoginAddressReservationTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="address-alpha"
        )
        self.beta = Organization.objects.create(name="Beta", subdomain="address-beta")
        self.owner = self.make_owner("first", self.alpha)

    def make_owner(self, name, organization):
        user = get_user_model().objects.create_user(username=name)
        return AccountOwnership.objects.create(user=user, organization=organization)

    def reserve(self, owner, email, kind="personal", replacement=False):
        return reserve_login_address(
            owner, kind=kind, email=email, replacement=replacement
        )

    def test_two_initial_addresses_are_reserved_unverified(self):
        personal = self.reserve(self.owner, "  Straße@Example.test  ")
        organization = self.reserve(self.owner, "Person@school.test", "organization")
        self.assertEqual(personal.email, "Straße@Example.test")
        self.assertEqual(personal.email_key, "strasse@example.test")
        self.assertEqual(personal.organization_id, self.alpha.pk)
        self.assertIsNone(personal.verified_at)
        self.assertFalse(personal.is_replacement)
        self.assertIsNone(organization.verified_at)

    def test_uniqueness_applies_across_kinds_and_pending_replacements(self):
        first = self.reserve(self.owner, "shared@example.test")
        second_owner = self.make_owner("second", self.alpha)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(second_owner, "SHARED@example.test", "organization")
        self.reserve(self.owner, "next@example.test", replacement=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(second_owner, "NEXT@example.test")
        first.refresh_from_db()
        self.assertEqual(first.email, "shared@example.test")
        self.assertIsNone(first.verified_at)

    def test_unicode_casefold_collisions_are_rejected(self):
        self.reserve(self.owner, "Straße@example.test")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(
                self.make_owner("unicode-second", self.alpha), "STRASSE@example.test"
            )

    def test_address_can_be_reserved_in_distinct_tenants_and_platform(self):
        first = self.reserve(self.owner, "shared@example.test")
        other = self.reserve(self.make_owner("beta", self.beta), "SHARED@example.test")
        platform = self.reserve(
            self.make_owner("platform", None), "shared@example.test"
        )
        self.assertNotEqual(first.pk, other.pk)
        self.assertNotEqual(first.pk, platform.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(self.make_owner("platform-two", None), "SHARED@example.test")

    def test_replacement_does_not_change_existing_address(self):
        existing = self.reserve(self.owner, "old@example.test")
        ScopedLoginAddress.objects.filter(pk=existing.pk).update(
            verified_at=timezone.now()
        )
        pending = self.reserve(self.owner, "new@example.test", replacement=True)
        existing.refresh_from_db()
        self.assertIsNotNone(existing.verified_at)
        self.assertEqual(existing.email, "old@example.test")
        self.assertTrue(pending.is_replacement)
        self.assertIsNone(pending.verified_at)

    def test_replacement_requires_a_current_address(self):
        with self.assertRaises(ValidationError):
            self.reserve(self.owner, "new@example.test", replacement=True)
        self.assertFalse(ScopedLoginAddress.objects.exists())

    def test_only_one_current_and_one_replacement_per_kind(self):
        self.reserve(self.owner, "one@example.test")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(self.owner, "two@example.test")
        self.reserve(self.owner, "three@example.test", replacement=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.reserve(self.owner, "four@example.test", replacement=True)

    def test_invalid_inputs_are_rejected_without_writes(self):
        for kind, email in (
            ("invalid", "person@example.test"),
            ("personal", "invalid"),
            ("personal", None),
            ("personal", "a" * 250 + "@example.test"),
        ):
            with (
                self.subTest(kind=kind, email=email),
                self.assertRaises(ValidationError),
            ):
                self.reserve(self.owner, email, kind)
        with self.assertRaises(ValueError):
            self.reserve(AccountOwnership(), "person@example.test")
        with self.assertRaises(ValidationError):
            self.reserve(self.owner, "person@example.test", replacement="yes")
        self.assertFalse(ScopedLoginAddress.objects.exists())

    def test_stale_owner_uses_database_scope_and_does_not_enable_user(self):
        self.owner.user.is_active = False
        self.owner.user.save(update_fields=["is_active"])
        self.owner.organization = self.beta
        address = self.reserve(self.owner, "person@example.test")
        self.assertEqual(address.organization_id, self.alpha.pk)
        self.owner.user.refresh_from_db()
        self.assertFalse(self.owner.user.is_active)

    def test_owner_scope_change_rejects_further_reservations(self):
        self.reserve(self.owner, "person@example.test")
        AccountOwnership.objects.filter(pk=self.owner.pk).update(organization=self.beta)
        with self.assertRaises(ValidationError):
            self.reserve(self.owner, "other@example.test", "organization")
        AccountOwnership.objects.filter(pk=self.owner.pk).update(organization=None)
        with self.assertRaises(ValidationError):
            self.reserve(self.owner, "other@example.test", "organization")
        self.assertEqual(ScopedLoginAddress.objects.count(), 1)

    def test_database_rejects_invalid_keys_kinds_and_verified_replacement(self):
        for values in (
            {"email_key": ""},
            {"email_key": " UPPER@example.test"},
            {"kind": "other"},
            {"is_replacement": True, "verified_at": timezone.now()},
            {"email": ""},
        ):
            with self.subTest(values=values), self.assertRaises(IntegrityError):
                with transaction.atomic():
                    fields = {
                        "ownership": self.owner,
                        "organization": self.alpha,
                        "email": "valid@example.test",
                        "email_key": "valid@example.test",
                        "kind": "personal",
                    }
                    fields.update(values)
                    ScopedLoginAddress.objects.create(**fields)
