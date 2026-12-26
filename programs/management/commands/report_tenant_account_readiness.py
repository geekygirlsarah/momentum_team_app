"""Report what needs attention before scoped login is switched on."""

from django.core.management.base import BaseCommand

from programs.utils.tenant_account_readiness import (
    TenantAccountReadiness,
    summarize_findings,
)


class Command(BaseCommand):
    help = (
        "Read-only check of accounts and profiles before scoped login is "
        "switched on. Lists each finding by ID, then a summary grouped into "
        "'Fix before the switch-over', 'Worth a look', and 'Normal', with "
        "how to fix each type. Use --summary-only to skip the per-ID list."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--summary-only",
            action="store_true",
            help="Print only the grouped summary, not one line per finding.",
        )

    def handle(self, *args, **options):
        findings = TenantAccountReadiness().collect()
        self.stdout.write("Switch-over readiness report (read-only, IDs only).")
        self.stdout.write(
            "Matching email addresses do not prove identity; confirm who a "
            "person is before changing their login address."
        )
        if not options["summary_only"]:
            for finding in findings:
                self.stdout.write(f"{finding.code} {finding.details}")
        self.stdout.write(f"Findings: {len(findings)}")
        self.stdout.write("")
        for group in summarize_findings(findings):
            self.stdout.write(f"== {group['label']} ({group['total']}) ==")
            self.stdout.write(f"   {group['description']}")
            if not group["types"]:
                self.stdout.write("   Nothing here.")
            for item in group["types"]:
                guide = item["guide"]
                self.stdout.write(f"- {guide.title}: {item['count']}")
                self.stdout.write(f"    What it means: {guide.meaning}")
                self.stdout.write(f"    How to fix: {guide.fix}")
            self.stdout.write("")
