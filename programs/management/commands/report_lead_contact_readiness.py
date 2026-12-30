"""Read-only report of Lead Mentor notification contact readiness."""

from django.core.management.base import BaseCommand, CommandError

from organizations.models import Organization, UserOrganizationMembership
from programs.utils import contact_email


class Command(BaseCommand):
    help = "Report missing Lead Mentor notification contacts without sending or changing data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization", help="Limit the report to an organization subdomain."
        )

    def handle(self, *args, **options):
        organizations = Organization.objects.order_by("pk")
        subdomain = options["organization"]
        if subdomain is not None:
            organizations = organizations.filter(subdomain=subdomain)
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
            _, problem = contact_email.assess_lead_mentor_contact(membership)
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
