"""Read-only report of Lead Mentor notification contact readiness."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from organizations.models import Organization, UserOrganizationMembership
from programs.utils.contact_email import profile_contact_email


def assess_lead_mentor_contact(membership):
    profile = getattr(membership.user, "adult_profile", None)
    if (
        profile is None
        or profile.organization_id != membership.organization_id
        or profile.is_incomplete_application_profile
    ):
        return None, "NO_LOCAL_PROFILE"
    address = profile_contact_email(profile)
    if not address:
        return None, "NO_CONTACT"
    try:
        validate_email(address)
    except ValidationError:
        return None, "INVALID_CONTACT"
    return address, None


class Command(BaseCommand):
    help = "Report missing Lead Mentor notification contacts without sending or changing data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization", help="Limit the report to an organization slug."
        )

    def handle(self, *args, **options):
        organizations = Organization.objects.order_by("pk")
        slug = options["organization"]
        if slug is not None:
            organizations = organizations.filter(slug=slug)
            if not organizations.exists():
                raise CommandError("Organization not found.")
        organization_ids = list(organizations.values_list("pk", flat=True))
        usable = {pk: False for pk in organization_ids}
        memberships = (
            UserOrganizationMembership.objects.filter(
                organization_id__in=organization_ids,
                role="LeadMentor",
                is_active=True,
                user__is_active=True,
            )
            .select_related("user__adult_profile")
            .order_by("organization_id", "user_id")
        )
        self.stdout.write("Read-only Lead Mentor contact readiness report (IDs only).")
        findings = 0
        for membership in memberships.iterator():
            _, problem = assess_lead_mentor_contact(membership)
            if problem is None:
                usable[membership.organization_id] = True
            else:
                findings += 1
                self.stdout.write(
                    f"{problem} organization={membership.organization_id} user={membership.user_id}"
                )
        for organization_id, has_contact in usable.items():
            if not has_contact:
                findings += 1
                self.stdout.write(f"NO_USABLE_CONTACT organization={organization_id}")
        self.stdout.write(f"Findings: {findings}")
