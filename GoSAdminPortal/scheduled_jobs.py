"""Privacy-safe lifecycle diagnostics for scheduled management commands.

``dispatch_completed`` counts notification calls that returned without raising,
not backend acceptance or delivery; commands preserve their legacy send behavior.
"""

import logging
import re
import time
from uuid import uuid4

logger = logging.getLogger(__name__)


class JobDiagnostics:
    def __init__(self, job, *, dry_run, count_keys):
        self.job = job
        self.dry_run = dry_run
        self.run_id = uuid4().hex
        self.organization_id = None
        self.counts = dict.fromkeys(count_keys, 0)
        self.status = "success"
        self.organizations = {}

    def __enter__(self):
        self.started = time.monotonic()
        logger.info(
            "scheduled_job event=start job=%s run_id=%s dry_run=%s",
            self.job,
            self.run_id,
            self.dry_run,
        )
        return self

    def add_counts(self, counts):
        for key in self.counts:
            self.counts[key] += counts[key]

    def record(self, key, *, organization_id=None, amount=1):
        self.counts[key] += amount
        if organization_id is not None:
            counts = self.organizations.setdefault(organization_id, {})
            counts[key] = counts.get(key, 0) + amount

    def organization_complete(self, organization_id, counts):
        counts = {key: counts[key] for key in self.counts if key in counts}
        logger.info(
            "scheduled_job event=organization job=%s run_id=%s dry_run=%s "
            "organization_id=%s %s",
            self.job,
            self.run_id,
            self.dry_run,
            organization_id,
            self._format_counts(counts),
        )

    def _format_counts(self, counts):
        return " ".join(f"{key}={value}" for key, value in counts.items())

    def __exit__(self, exc_type, exc_value, traceback):
        for organization_id, counts in self.organizations.items():
            self.organization_complete(organization_id, counts)
        logger.info(
            "scheduled_job event=complete job=%s run_id=%s dry_run=%s "
            "organization_id=%s status=%s exception_type=%s duration_ms=%d %s",
            self.job,
            self.run_id,
            self.dry_run,
            self.organization_id,
            "error" if exc_type else self.status,
            (
                re.sub(r"[^A-Za-z0-9_]", "_", exc_type.__name__)[:80]
                if exc_type
                else "none"
            ),
            int((time.monotonic() - self.started) * 1000),
            self._format_counts(self.counts),
        )
