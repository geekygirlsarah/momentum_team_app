"""Assign one reviewed account to its organization; preview by default."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from audit.events import AuditEvent
from audit.service import log_event
from organizations.login_email_policy import (
    organization_login_email_allowed_for_roles,
)
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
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
        parser.add_argument(
            "--login-email",
            help=(
                "Initial login address selected after identity review; "
                "it must be verified by code before login."
            ),
        )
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
        login_email = options["login_email"]
        login_email_key = None
        if login_email is not None:
            try:
                login_email_key = normalize_login_email(login_email)
            except ValidationError:
                raise CommandError("A valid initial login email is required.") from None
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
            if existing is not None and existing.organization_id != organization.pk:
                raise CommandError("Account already has a different owner.")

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
            membership_roles = UserOrganizationMembership.objects.filter(
                user=user, organization=organization
            ).values_list("role", flat=True)
            if login_email_key is not None and not (
                organization_login_email_allowed_for_roles(
                    organization, membership_roles, login_email
                )
            ):
                raise CommandError(
                    "Initial login address does not comply with the organization's login policy."
                )
            if profile_orgs - {organization.pk}:
                raise CommandError("Account has a profile in another organization.")

            if login_email_key is not None:
                owners = AccountOwnership.objects.filter(
                    organization=organization, login_email_key=login_email_key
                )
                if existing is not None:
                    owners = owners.exclude(pk=existing.pk)
                if (
                    owners.exists()
                    or ScopedLoginAddress.objects.filter(
                        organization=organization, email_key=login_email_key
                    ).exists()
                ):
                    raise CommandError(
                        "Initial login address conflicts with an existing identity "
                        "in this organization."
                    )
            if existing is not None:
                if login_email is not None:
                    if existing.login_email is not None:
                        raise CommandError(
                            "An existing login identity cannot be replaced by this command."
                        )
                    if not options["execute"]:
                        self.stdout.write(
                            f"DRY RUN: user={user.pk} organization={organization.pk}; "
                            "would add an initial login address pending code verification."
                        )
                        return
                    existing.login_email = login_email.strip()
                    existing.login_email_key = login_email_key
                    try:
                        existing.save(update_fields=["login_email", "login_email_key"])
                    except IntegrityError:
                        raise CommandError(
                            "Could not claim the initial login identity; review "
                            "existing ownership and scoped identity conflicts."
                        ) from None
                    audit = log_event(
                        event=AuditEvent.ROLE_CHANGED,
                        resource=existing,
                        actor=actor,
                        organization=organization,
                        before={
                            "user_id": user.pk,
                            "organization_id": organization.pk,
                        },
                        after={
                            "user_id": user.pk,
                            "organization_id": organization.pk,
                            "login_email_pending_verification": True,
                        },
                        notes=(
                            "Assigned initial scoped login address during tenant "
                            "account transition."
                        ),
                    )
                    if audit is None:
                        raise CommandError(
                            "Audit logging failed; login address was not assigned."
                        )
                    self.stdout.write(
                        f"Added an initial login address for user={user.pk}; "
                        "verification is required before login."
                    )
                    return
                self.stdout.write("Account is already assigned to this organization.")
                return

            if not options["execute"]:
                identity_status = (
                    " initial login address pending code verification;"
                    if login_email is not None
                    else ""
                )
                self.stdout.write(
                    f"DRY RUN: user={user.pk} organization={organization.pk};"
                    f"{identity_status} no changes made."
                )
                return

            try:
                ownership = AccountOwnership.objects.create(
                    user=user,
                    organization=organization,
                    login_email=(
                        login_email.strip() if login_email is not None else None
                    ),
                    login_email_key=login_email_key,
                )
            except IntegrityError:
                raise CommandError(
                    "Could not claim the initial login identity; review existing "
                    "ownership and scoped identity conflicts."
                ) from None
            audit = log_event(
                event=AuditEvent.ROLE_CHANGED,
                resource=ownership,
                actor=actor,
                organization=organization,
                after={
                    "user_id": user.pk,
                    "organization_id": organization.pk,
                    "login_email_pending_verification": login_email is not None,
                },
                notes="Assigned account ownership during tenant account transition.",
            )
            if audit is None:
                raise CommandError("Audit logging failed; ownership was not assigned.")
            self.stdout.write(
                f"Created account ownership for user={user.pk} organization={organization.pk}."
            )
