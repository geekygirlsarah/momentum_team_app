"""Assign one reviewed account to its organization; preview by default."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from audit.events import AuditEvent
from audit.service import log_event
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from programs.models import Adult, Student


class Command(BaseCommand):
    help = (
        "Preview or assign ownership of one non-superuser account with an existing "
        "membership in exactly one organization."
    )

    def add_arguments(self, parser):
        parser.add_argument("--user-id", required=True, type=int)
        parser.add_argument("--organization-id", required=True, type=int)
        parser.add_argument("--actor-id", required=True, type=int)
        parser.add_argument("--execute", action="store_true")
        parser.add_argument(
            "--confirm-quiescent",
            action="store_true",
            help="Confirm that account and membership writers are stopped.",
        )

    def handle(self, *args, **options):
        if options["execute"] and not options["confirm_quiescent"]:
            raise CommandError(
                "Execution requires --confirm-quiescent after stopping account "
                "and membership writers."
            )
        User = get_user_model()
        with transaction.atomic():
            actor = User.objects.filter(
                pk=options["actor_id"], is_active=True, is_superuser=True
            ).first()
            if actor is None:
                raise CommandError("Actor must be an active platform superuser.")
            user = (
                User.objects.select_for_update().filter(pk=options["user_id"]).first()
            )
            if user is None:
                raise CommandError("User not found.")
            if user.is_superuser:
                raise CommandError("Superuser accounts require separate review.")
            organization = Organization.objects.filter(
                pk=options["organization_id"]
            ).first()
            if organization is None:
                raise CommandError("Organization not found.")

            existing = AccountOwnership.objects.filter(user=user).first()
            if existing is not None:
                if existing.organization_id != organization.pk:
                    raise CommandError("Account already has a different owner.")
                self.stdout.write("Account is already assigned to this organization.")
                return

            membership_orgs = set(
                UserOrganizationMembership.objects.filter(user=user).values_list(
                    "organization_id", flat=True
                )
            )
            profile_orgs = set()
            for model in (Adult, Student):
                profile_orgs.update(
                    model.all_objects.filter(user=user).values_list(
                        "organization_id", flat=True
                    )
                )
            if membership_orgs != {organization.pk}:
                raise CommandError(
                    "Account must have memberships in exactly the selected organization."
                )
            if profile_orgs - {organization.pk}:
                raise CommandError("Account has a profile in another organization.")

            if not options["execute"]:
                self.stdout.write(
                    f"DRY RUN: user={user.pk} organization={organization.pk}; no changes made."
                )
                return

            ownership = AccountOwnership.objects.create(
                user=user, organization=organization
            )
            audit = log_event(
                event=AuditEvent.ROLE_CHANGED,
                resource=ownership,
                actor=actor,
                organization=organization,
                after={"user_id": user.pk, "organization_id": organization.pk},
                notes="Assigned account ownership during tenant account transition.",
            )
            if audit is None:
                raise CommandError("Audit logging failed; ownership was not assigned.")
            self.stdout.write(
                f"Created account ownership for user={user.pk} organization={organization.pk}."
            )
