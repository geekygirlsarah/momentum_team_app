"""Send organization-scoped travel approval and outstanding-action reminders."""

from django.core.management.base import BaseCommand, CommandError

from momentum.scheduled_jobs import JobDiagnostics
from organizations.models import Organization
from travel.reminders import MAX_BATCH_SIZE, run_travel_reminder_batch


class Command(BaseCommand):
    help = "Send due travel reminders for all active organizations, or one selected organization."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization",
            help="Subdomain of one active organization (default: all active organizations).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=200,
            help=f"Maximum signups to process per organization (1-{MAX_BATCH_SIZE}; default 200).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show eligible reminder count without claiming or sending.",
        )

    def handle(self, *args, **options):
        with JobDiagnostics(
            "send_travel_reminders",
            dry_run=options["dry_run"],
            count_keys=(
                "planned",
                "sent",
                "failed",
                "unknown",
                "no_recipients",
                "skipped",
            ),
        ) as diagnostics:
            return self._run(diagnostics, **options)

    def _run(self, diagnostics, **options):
        organizations = Organization.objects.filter(is_active=True)
        if options["organization"] is not None:
            subdomain = options["organization"].strip()
            organizations = organizations.filter(subdomain__iexact=subdomain)
            if not organizations.exists():
                raise CommandError(
                    "An active organization with that subdomain was not found."
                )
        limit = options["limit"]
        if not 1 <= limit <= MAX_BATCH_SIZE:
            raise CommandError(f"--limit must be between 1 and {MAX_BATCH_SIZE}.")

        summary = dict.fromkeys(
            ("planned", "sent", "failed", "unknown", "no_recipients", "skipped"), 0
        )
        for organization in organizations.order_by("pk").iterator():
            diagnostics.organization_id = organization.pk
            result = run_travel_reminder_batch(
                organization,
                dry_run=options["dry_run"],
                limit=limit,
            )
            diagnostics.add_counts(result)
            diagnostics.organization_complete(organization.pk, result)
            for key, count in result.items():
                summary[key] += count
            if options["organization"] is None:
                diagnostics.organization_id = None
        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"Dry run: {summary['planned']} reminder message(s) would be sent. "
                    "No email was sent and no delivery claim was created."
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                "Travel reminders complete: "
                f"sent={summary['sent']}, failed={summary['failed']}, "
                f"unknown={summary['unknown']}, "
                f"no_recipients={summary['no_recipients']}, "
                f"skipped={summary['skipped']}."
            )
        )
