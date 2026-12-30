"""Management command to send automated reminder emails for upcoming outreach events.

Usage:
    python manage.py send_outreach_reminders
    python manage.py send_outreach_reminders --days-ahead 1
    python manage.py send_outreach_reminders --dry-run
    python manage.py send_outreach_reminders --date 2026-11-15
"""

import logging
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import F, Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_date

from GoSAdminPortal.scheduled_jobs import JobDiagnostics
from outreach.models import OutreachMentorSignup, OutreachShift, OutreachSignup
from outreach.services import (
    adult_recipient_email,
    notify_mentor_outreach_reminder,
    notify_outreach_reminder,
    student_recipient_email,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Send reminder emails to students and mentors signed up for outreach events "
        "happening the next day."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days-ahead",
            type=int,
            default=1,
            help="Number of days ahead to look for outreach events (default: 1)",
        )
        parser.add_argument(
            "--date",
            type=str,
            default=None,
            help="Explicit target date (YYYY-MM-DD) for outreach events",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print what would be sent without actually sending emails",
        )
        parser.add_argument(
            "--email",
            type=str,
            default=None,
            help="Filter to send only to a specific recipient email",
        )

    def handle(self, *args, **options):
        with JobDiagnostics(
            "send_outreach_reminders",
            dry_run=options["dry_run"],
            count_keys=("planned", "dispatch_completed", "not_sent"),
        ) as diagnostics:
            return self._run(diagnostics, **options)

    def _run(self, diagnostics, **options):
        days_ahead = options["days_ahead"]
        dry_run = options["dry_run"]
        email_filter = options["email"]
        date_str = options["date"]

        if date_str:
            target_date = parse_date(date_str)
            if not target_date:
                diagnostics.status = "invalid"
                self.stderr.write(
                    self.style.ERROR(
                        f"Invalid date format: {date_str}. Use YYYY-MM-DD."
                    )
                )
                return
        else:
            target_date = timezone.localdate() + timedelta(days=days_ahead)

        self.stdout.write(f"Checking for outreach events on {target_date}...")
        logger.info(
            "Checking for outreach events on %s (days_ahead=%s, dry_run=%s)",
            target_date,
            days_ahead,
            dry_run,
        )

        local_signups = (
            OutreachSignup.objects.filter(
                organization_id=F("shift__organization_id"),
                student__organization_id=F("shift__organization_id"),
                student__enrollment__organization_id=F("shift__organization_id"),
                student__enrollment__student__organization_id=F(
                    "shift__organization_id"
                ),
                student__enrollment__program__organization_id=F(
                    "shift__organization_id"
                ),
                student__enrollment__active=True,
                student__enrollment__program__active=True,
                student__graduated=False,
                shift__event__organization_id=F("shift__organization_id"),
            )
            .filter(
                Q(shift__event__program__isnull=True)
                | Q(shift__event__program__organization_id=F("shift__organization_id"))
            )
            .filter(
                Q(shift__event__program__isnull=True)
                | Q(student__enrollment__program_id=F("shift__event__program_id"))
            )
            .select_related("student")
            .distinct()
        )
        local_mentor_signups = (
            OutreachMentorSignup.objects.filter(
                organization_id=F("shift__organization_id"),
                adult__organization_id=F("shift__organization_id"),
                adult__is_mentor=True,
                adult__mentor_active=True,
                shift__event__organization_id=F("shift__organization_id"),
            )
            .filter(
                Q(shift__event__program__isnull=True)
                | Q(shift__event__program__organization_id=F("shift__organization_id"))
            )
            .select_related("adult")
        )
        shifts = (
            OutreachShift.objects.filter(
                date=target_date,
                organization__is_active=True,
                event__organization_id=F("organization_id"),
            )
            .filter(
                Q(event__program__isnull=True)
                | Q(event__program__organization_id=F("organization_id"))
            )
            .filter(Q(event__program__isnull=True) | Q(event__program__active=True))
            .select_related("event__organization", "event__program")
            .prefetch_related(
                Prefetch("signups", queryset=local_signups),
                Prefetch("mentor_signups", queryset=local_mentor_signups),
            )
            .order_by("start_time")
        )

        if not shifts.exists():
            self.stdout.write(
                self.style.SUCCESS(f"No outreach shifts found for {target_date}.")
            )
            logger.info("No outreach shifts found for %s", target_date)
            return

        total_sent = 0
        email_filter_lower = email_filter.lower().strip() if email_filter else None
        student_groups = {}
        mentor_groups = {}
        shifts_by_id = {}

        for shift in shifts:
            shifts_by_id[shift.pk] = shift
            self.stdout.write(
                f"Processing outreach shift ({shift.date} "
                f"{shift.start_time}-{shift.end_time})..."
            )

            # Student signups
            for signup in shift.signups.all():
                email = student_recipient_email(signup.student)
                if not email:
                    continue
                if email_filter_lower and email.lower() != email_filter_lower:
                    continue

                group_key = (signup.organization_id, shift.event_id, signup.student_id)
                student_groups.setdefault(group_key, []).append(signup)

            # Mentor signups
            for mentor_signup in shift.mentor_signups.all():
                email = adult_recipient_email(mentor_signup.adult)
                if not email:
                    continue
                if email_filter_lower and email.lower() != email_filter_lower:
                    continue

                group_key = (
                    mentor_signup.organization_id,
                    shift.event_id,
                    mentor_signup.adult_id,
                )
                mentor_groups.setdefault(group_key, []).append(mentor_signup)

        for signups in student_groups.values():
            organization_id = signups[0].organization_id
            diagnostics.record("planned", organization_id=organization_id)
            if dry_run:
                self.stdout.write("  [DRY RUN] Would send a student reminder.")
                logger.info("[DRY RUN] Would send an outreach student reminder.")
            elif notify_outreach_reminder(
                signups[0], signups=signups, shifts_by_id=shifts_by_id
            ):
                total_sent += 1
                diagnostics.record(
                    "dispatch_completed", organization_id=organization_id
                )
                self.stdout.write("  Sent an outreach student reminder.")
                logger.info("Sent an outreach student reminder.")
            else:
                diagnostics.record("not_sent", organization_id=organization_id)

        for mentor_signups in mentor_groups.values():
            organization_id = mentor_signups[0].organization_id
            diagnostics.record("planned", organization_id=organization_id)
            if dry_run:
                self.stdout.write("  [DRY RUN] Would send a mentor reminder.")
                logger.info("[DRY RUN] Would send an outreach mentor reminder.")
            elif notify_mentor_outreach_reminder(
                mentor_signups[0],
                signups=mentor_signups,
                shifts_by_id=shifts_by_id,
            ):
                total_sent += 1
                diagnostics.record(
                    "dispatch_completed", organization_id=organization_id
                )
                self.stdout.write("  Sent an outreach mentor reminder.")
                logger.info("Sent an outreach mentor reminder.")
            else:
                diagnostics.record("not_sent", organization_id=organization_id)

        if dry_run:
            self.stdout.write(
                self.style.WARNING("Dry run complete. No emails were sent.")
            )
            logger.info("Dry run complete for outreach reminders. No emails were sent.")
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Successfully sent {total_sent} outreach reminder email(s)."
                )
            )
            logger.info(
                "Completed outreach reminders: successfully sent %d email(s)",
                total_sent,
            )
