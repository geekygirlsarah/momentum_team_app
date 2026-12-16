"""Report account ownership conflicts before a tenant-account transition."""

from django.core.management.base import BaseCommand

from programs.utils.tenant_account_readiness import TenantAccountReadiness


class Command(BaseCommand):
    help = (
        "Report account ownership and email conflicts for the proposed "
        "tenant-account transition. Read-only; no identities are inferred."
    )

    def handle(self, *args, **options):
        findings = TenantAccountReadiness().collect()
        self.stdout.write("Read-only tenant-account readiness report (IDs only).")
        self.stdout.write(
            "Findings require review; matching addresses do not establish identity."
        )
        for finding in findings:
            self.stdout.write(f"{finding.code} {finding.details}")
        self.stdout.write(f"Findings: {len(findings)}")
