from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from audit.models import AuditLog
from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.utils import update_organization_settings
from programs.models import Adult

User = get_user_model()


class AssignAccountOwnershipTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Alpha", subdomain="assignment-alpha"
        )
        self.other = Organization.objects.create(
            name="Beta", subdomain="assignment-beta"
        )
        self.operator = User.objects.create_superuser(username="assignment-operator")
        self.user = User.objects.create_user(username="assignment-user")
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )

    def run_command(self, user=None, organization=None, **options):
        output = StringIO()
        if options.get("execute") and "confirm_quiescent" not in options:
            options["confirm_quiescent"] = True
        call_command(
            "assign_account_ownership",
            user_id=(user or self.user).pk,
            organization_id=(organization or self.org).pk,
            actor_id=self.operator.pk,
            stdout=output,
            **options,
        )
        return output.getvalue()

    def test_preview_is_read_only_and_execute_is_audited_and_idempotent(self):
        self.assertIn("DRY RUN", self.run_command())
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())
        self.assertIn("Created", self.run_command(execute=True))
        self.assertEqual(self.user.account_ownership.organization, self.org)
        self.assertEqual(AuditLog.objects.filter(actor=self.operator).count(), 1)
        self.assertIn("already assigned", self.run_command(execute=True))
        self.assertEqual(AuditLog.objects.filter(actor=self.operator).count(), 1)

    def test_other_organization_membership_or_profile_blocks_assignment(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.other, role="Student", is_active=False
        )
        with self.assertRaises(CommandError):
            self.run_command(execute=True)
        UserOrganizationMembership.objects.filter(
            user=self.user, organization=self.other
        ).delete()
        Adult.objects.create(
            user=self.user,
            organization=self.other,
            legal_first_name="Foreign",
            last_name="Profile",
        )
        with self.assertRaises(CommandError):
            self.run_command(execute=True)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_rejects_superuser_or_account_without_local_membership(self):
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        with self.assertRaises(CommandError):
            self.run_command(execute=True)
        self.user.is_superuser = False
        self.user.save(update_fields=["is_superuser"])
        self.membership.delete()
        with self.assertRaises(CommandError):
            self.run_command(execute=True)

    def test_existing_owner_is_never_reassigned(self):
        AccountOwnership.objects.create(user=self.user, organization=self.other)
        with self.assertRaises(CommandError):
            self.run_command(execute=True)
        self.assertEqual(self.user.account_ownership.organization, self.other)

    def test_audit_failure_rolls_back_assignment(self):
        with patch(
            "programs.management.commands.assign_account_ownership.log_event",
            return_value=None,
        ):
            with self.assertRaises(CommandError):
                self.run_command(execute=True)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_requires_active_platform_superuser_as_operator(self):
        self.operator.is_active = False
        self.operator.save(update_fields=["is_active"])
        with self.assertRaises(CommandError):
            self.run_command(execute=True)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_execution_requires_confirmation_that_writers_are_stopped(self):
        with self.assertRaises(CommandError):
            self.run_command(execute=True, confirm_quiescent=False)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_initial_login_address_is_stored_unverified_without_audit_disclosure(self):
        email = "Initial@example.test"
        output = self.run_command(execute=True, login_email=email)

        owner = AccountOwnership.objects.get(user=self.user)
        self.assertEqual(owner.login_email, email)
        self.assertEqual(owner.login_email_key, "initial@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.assertNotIn(email, output)
        audit = AuditLog.objects.get(actor=self.operator)
        self.assertNotIn(email, str(audit.after))

    def test_initial_login_address_must_follow_forced_organization_email_policy(self):
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )

        with self.assertRaisesMessage(CommandError, "(@school.example)") as raised:
            self.run_command(execute=True, login_email="initial@example.test")
        self.assertNotIn("initial@example.test", str(raised.exception))
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

        self.run_command(execute=True, login_email="initial@dept.school.example")
        owner = AccountOwnership.objects.get(user=self.user)
        self.assertEqual(owner.login_email, "initial@dept.school.example")
        self.assertIsNone(owner.login_email_verified_at)

    def test_inactive_membership_role_does_not_apply_login_policy(self):
        """A former mentor (inactive Mentor membership) who is still an active
        parent only needs an address the Parent role allows."""
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        self.membership.is_active = False
        self.membership.save(update_fields=["is_active"])
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Parent"
        )

        self.run_command(execute=True, login_email="parent@example.test")

        owner = AccountOwnership.objects.get(user=self.user)
        self.assertEqual(owner.login_email, "parent@example.test")

    def test_initial_login_address_can_be_added_to_existing_owner_only_once(self):
        owner = AccountOwnership.objects.create(user=self.user, organization=self.org)
        self.run_command(execute=True, login_email="initial@example.test")

        owner.refresh_from_db()
        self.assertEqual(owner.login_email, "initial@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        with self.assertRaises(CommandError):
            self.run_command(execute=True, login_email="replacement@example.test")
        owner.refresh_from_db()
        self.assertEqual(owner.login_email, "initial@example.test")

    def test_existing_owner_with_foreign_association_cannot_get_login_address(self):
        owner = AccountOwnership.objects.create(user=self.user, organization=self.org)
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.other, role="Parent", is_active=False
        )
        with self.assertRaises(CommandError):
            self.run_command(execute=True, login_email="initial@example.test")
        owner.refresh_from_db()
        self.assertIsNone(owner.login_email)

    def test_invalid_initial_login_address_does_not_assign_ownership(self):
        with self.assertRaises(CommandError):
            self.run_command(execute=True, login_email="invalid address")
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_initial_login_address_conflicts_are_scoped_and_do_not_leak_address(self):
        email = "shared@example.test"
        other_user = User.objects.create_user(username="assignment-other-owner")
        AccountOwnership.objects.create(
            user=other_user,
            organization=self.org,
            login_email=email,
            login_email_key=email,
        )
        with self.assertRaises(CommandError) as raised:
            self.run_command(execute=True, login_email=email.upper())
        self.assertNotIn(email, str(raised.exception))
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())
        AccountOwnership.objects.filter(user=other_user).delete()

        foreign_user = User.objects.create_user(username="assignment-foreign-owner")
        foreign_owner = AccountOwnership.objects.create(
            user=foreign_user, organization=self.other
        )
        reserve_login_address(
            foreign_owner, kind=ScopedLoginAddress.PERSONAL, email=email
        )
        self.run_command(execute=True, login_email=email)
        self.assertEqual(
            AccountOwnership.objects.get(user=self.user).login_email_key, email
        )

    def test_initial_login_address_conflicts_with_local_reservations(self):
        other_user = User.objects.create_user(username="assignment-reserved-owner")
        owner = AccountOwnership.objects.create(user=other_user, organization=self.org)
        reserve_login_address(
            owner,
            kind=ScopedLoginAddress.PERSONAL,
            email="reserved@example.test",
        )
        with self.assertRaises(CommandError):
            self.run_command(execute=True, login_email="reserved@example.test")
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_inactive_membership_counts_as_an_association(self):
        self.membership.is_active = False
        self.membership.save(update_fields=["is_active"])
        self.assertIn("DRY RUN", self.run_command())
