"""Seed an organization's Mentor Data Access Agreement from a markdown file.

Usage:
    python manage.py seed_mentor_agreement --organization team --file path/to/policy.md
    python manage.py seed_mentor_agreement --organization team --deactivate
"""

from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from organizations.models import Organization
from programs.models import MentorAgreement

DEFAULT_SLUG = "data-access-policy"


class Command(BaseCommand):
    help = "Create or update a Mentor Agreement from a markdown file."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization",
            required=True,
            help="Subdomain of the organization that owns the agreement.",
        )
        parser.add_argument(
            "--file",
            type=str,
            help="Path to the organization's agreement markdown file.",
        )
        parser.add_argument(
            "--slug",
            type=str,
            default=DEFAULT_SLUG,
            help="Slug identifier for the agreement (default: data-access-policy)",
        )
        parser.add_argument(
            "--agreement-version",
            type=int,
            default=None,
            help="Version number to use (default: next integer)",
        )
        parser.add_argument(
            "--deactivate",
            action="store_true",
            help="Deactivate all active versions of this slug",
        )

    def handle(self, *args, **options):
        slug = options["slug"]
        try:
            organization = Organization.objects.get(subdomain=options["organization"])
        except Organization.DoesNotExist:
            raise CommandError("Organization not found.") from None

        if options["deactivate"]:
            deactivated = MentorAgreement.objects.filter(
                organization=organization, is_active=True, slug=slug
            ).update(is_active=False)
            self.stdout.write(
                self.style.SUCCESS(
                    f"Deactivated {deactivated} active agreement(s) for '{slug}'."
                )
            )
            return

        if not options["file"]:
            raise CommandError("--file is required unless --deactivate is specified.")
        file_path = Path(options["file"])
        if not file_path.exists():
            raise CommandError(f"File not found: {file_path}")

        content = file_path.read_text(encoding="utf-8")

        version = options["agreement_version"]
        if version is None:
            last = (
                MentorAgreement.objects.filter(organization=organization, slug=slug)
                .order_by("-version")
                .first()
            )
            version = (last.version + 1) if last else 1

        title = f"{organization.name} Mentor Data Access and Safeguarding Agreement"

        agreement, created = MentorAgreement.objects.update_or_create(
            organization=organization,
            slug=slug,
            version=version,
            defaults={
                "title": title,
                "content": content,
                "effective_date": date.today(),
                "is_active": True,
            },
        )

        if created:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Created '{slug}' agreement version {version} (active)."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Updated '{slug}' agreement version {version} (active)."
                )
            )
