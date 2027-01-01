from io import StringIO

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from audit.models import AuditLog
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.utils import update_organization_settings

User = get_user_model()


class BackfillAccountOwnershipTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Alpha", subdomain="backfill-alpha")
        self.other = Organization.objects.create(name="Beta", subdomain="backfill-beta")
        self.operator = User.objects.create_superuser(username="backfill-operator")

    def member(self, name, *emails, org=None, role="Mentor", primary=None):
        user = User.objects.create_user(username=name, email=f"{name}@user.test")
        UserOrganizationMembership.objects.create(
            user=user, organization=org or self.org, role=role
        )
        for email in emails:
            EmailAddress.objects.create(
                user=user, email=email, verified=True, primary=email == primary
            )
        return user

    def run_command(self, **options):
        output = StringIO()
        if options.get("execute") and "confirm_quiescent" not in options:
            options["confirm_quiescent"] = True
        call_command(
            "backfill_account_ownership",
            organization_id=self.org.pk,
            actor_id=self.operator.pk,
            stdout=output,
            **options,
        )
        return output.getvalue()

    def test_preview_is_read_only_then_execute_assigns_pending_verified_address(self):
        user = self.member("alice", "Alice@Example.test")

        preview = self.run_command()
        self.assertIn(f"user={user.pk} WOULD_ASSIGN", preview)
        self.assertFalse(AccountOwnership.objects.exists())

        output = self.run_command(execute=True)
        self.assertIn(f"user={user.pk} ASSIGNED", output)
        owner = AccountOwnership.objects.get(user=user)
        self.assertEqual(owner.organization, self.org)
        self.assertEqual(owner.login_email, "Alice@Example.test")
        self.assertEqual(owner.login_email_key, "alice@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.assertEqual(AuditLog.objects.filter(actor=self.operator).count(), 1)
        self.assertNotIn("example.test", output.lower())

        rerun = self.run_command(execute=True)
        self.assertIn("candidates=0", rerun)
        self.assertEqual(AuditLog.objects.filter(actor=self.operator).count(), 1)

    def test_never_uses_unverified_user_or_profile_email(self):
        user = self.member("bob")
        EmailAddress.objects.create(user=user, email="bob@unverified.test")

        output = self.run_command(execute=True)

        self.assertIn(f"user={user.pk} SKIP NO_VERIFIED_ADDRESS", output)
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())

    def test_multiple_verified_addresses_use_single_primary_or_skip(self):
        chosen = self.member(
            "carol", "carol@a.test", "carol@b.test", primary="carol@b.test"
        )
        unclear = self.member("dave", "dave@a.test", "dave@b.test")

        output = self.run_command(execute=True)

        self.assertEqual(
            AccountOwnership.objects.get(user=chosen).login_email, "carol@b.test"
        )
        self.assertIn(f"user={unclear.pk} SKIP AMBIGUOUS_VERIFIED_ADDRESSES", output)
        self.assertFalse(AccountOwnership.objects.filter(user=unclear).exists())

    def test_address_held_by_another_account_selects_neither(self):
        first = self.member("erin", "family@example.test")
        second = self.member("frank", "FAMILY@example.test")
        elsewhere = self.member("gina", "gina@example.test")
        outsider = User.objects.create_user(username="outsider")
        EmailAddress.objects.create(user=outsider, email="gina@example.test")
        claimed = self.member("hana", "hana@example.test")
        claimant = self.member("ivan", "ivan@example.test")
        EmailAddress.objects.create(user=claimant, email="Hana@example.test")

        output = self.run_command(execute=True)

        self.assertIn(f"user={claimant.pk} ASSIGNED", output)
        for user in (first, second, elsewhere, claimed):
            self.assertIn(f"user={user.pk} SKIP SHARED_ADDRESS", output)
        self.assertEqual(
            list(AccountOwnership.objects.values_list("user_id", flat=True)),
            [claimant.pk],
        )

    def test_superusers_and_other_organizations_are_not_assigned(self):
        admin = self.member("helen", "helen@example.test")
        admin.is_superuser = True
        admin.save(update_fields=["is_superuser"])
        foreign = self.member("ivan", "ivan@example.test", org=self.other)

        output = self.run_command(execute=True)

        self.assertIn(
            f"user={admin.pk} SKIP SUPERUSER_REQUIRES_CONVERSION_OR_SEPARATE_ACCOUNT",
            output,
        )
        self.assertNotIn(f"user={foreign.pk} ", output)
        self.assertFalse(AccountOwnership.objects.exists())

    def test_rejected_account_is_reported_and_others_continue(self):
        blocked = self.member("jane", "jane@example.test")
        UserOrganizationMembership.objects.create(
            user=blocked, organization=self.other, role="Parent", is_active=False
        )
        ok = self.member("kate", "kate@example.test")

        output = self.run_command(execute=True)

        self.assertIn(f"user={blocked.pk} SKIP REJECTED:", output)
        self.assertFalse(AccountOwnership.objects.filter(user=blocked).exists())
        self.assertTrue(AccountOwnership.objects.filter(user=ok).exists())

    def test_forced_organization_email_policy_is_enforced(self):
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        personal = self.member("liam", "liam@example.test")
        school = self.member("mia", "mia@school.example")

        output = self.run_command(execute=True)

        self.assertIn(f"user={personal.pk} SKIP REJECTED:", output)
        self.assertIn("requires Mentors to sign in with an organization email", output)
        self.assertNotIn("liam@example.test", output)
        self.assertFalse(AccountOwnership.objects.filter(user=personal).exists())
        self.assertTrue(AccountOwnership.objects.filter(user=school).exists())

    def test_existing_owner_without_address_gets_one(self):
        user = self.member("nina", "nina@example.test")
        AccountOwnership.objects.create(user=user, organization=self.org)

        self.run_command(execute=True)

        self.assertEqual(
            AccountOwnership.objects.get(user=user).login_email_key,
            "nina@example.test",
        )

    def test_execute_requires_quiescence_and_superuser_actor(self):
        user = self.member("owen", "owen@example.test")
        with self.assertRaises(CommandError):
            self.run_command(execute=True, confirm_quiescent=False)
        self.operator.is_superuser = False
        self.operator.save(update_fields=["is_superuser"])
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())
