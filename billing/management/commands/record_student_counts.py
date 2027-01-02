"""Record this month's active students for every organization.

Usage:
    python manage.py record_student_counts
    python manage.py record_student_counts --dry-run
"""

from django.core.management.base import BaseCommand, CommandError

from billing.services import record_student_counts
from momentum.scheduled_jobs import JobDiagnostics
from organizations.models import Organization


class Command(BaseCommand):
    help = "Record students with an active enrollment in the current month."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be recorded without writing anything",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        failed = []
        with JobDiagnostics(
            "record_student_counts",
            dry_run=dry_run,
            count_keys=("added", "upgraded", "failed"),
        ) as diagnostics:
            for organization in Organization.objects.order_by("pk"):
                try:
                    added, upgraded = record_student_counts(
                        organization, dry_run=dry_run
                    )
                except Exception as exc:
                    failed.append(organization.pk)
                    diagnostics.status = "error"
                    diagnostics.record("failed", organization_id=organization.pk)
                    self.stderr.write(
                        f"Organization {organization.pk} failed "
                        f"({type(exc).__name__})."
                    )
                    continue
                diagnostics.record(
                    "added", organization_id=organization.pk, amount=added
                )
                diagnostics.record(
                    "upgraded", organization_id=organization.pk, amount=upgraded
                )
                self.stdout.write(
                    f"Organization {organization.pk}: "
                    f"{'would add' if dry_run else 'added'} {added}, "
                    f"{'would upgrade' if dry_run else 'upgraded'} {upgraded}."
                )
        if failed:
            raise CommandError(
                f"Student counting failed for {len(failed)} organization(s)."
            )
