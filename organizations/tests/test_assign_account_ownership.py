from io import StringIO
from unittest.mock import patch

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
from programs.models import Adult

User = get_user_model()


class AssignAccountOwnershipTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Alpha", slug="assignment-alpha")
        self.other = Organization.objects.create(name="Beta", slug="assignment-beta")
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

    def test_inactive_membership_counts_as_an_association(self):
        self.membership.is_active = False
        self.membership.save(update_fields=["is_active"])
        self.assertIn("DRY RUN", self.run_command())
