"""Remove support conversations one year after they are closed."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from programs.models import SupportTicket


def retention_cutoff(now):
    try:
        return now.replace(year=now.year - 1)
    except ValueError:
        return now.replace(year=now.year - 1, day=28)


class Command(BaseCommand):
    help = "Report or delete help requests closed for at least one year."

    def add_arguments(self, parser):
        parser.add_argument(
            "--execute", action="store_true", help="Delete eligible support requests."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Report eligible requests only."
        )

    def handle(self, *args, **options):
        if options["execute"] and options["dry_run"]:
            raise CommandError("Choose either --execute or --dry-run.")
        cutoff = retention_cutoff(timezone.now())
        eligible = SupportTicket.objects.filter(
            status=SupportTicket.CLOSED, closed_at__lte=cutoff
        )
        if not options["execute"]:
            self.stdout.write(
                f"Dry run: {eligible.count()} closed support request(s) are eligible. "
                "Pass --execute to delete them and their messages."
            )
            return

        with transaction.atomic():
            ticket_ids = list(eligible.select_for_update().values_list("pk", flat=True))
            deleted = eligible.filter(pk__in=ticket_ids).count()
            eligible.filter(pk__in=ticket_ids).delete()
        self.stdout.write(f"Deleted {deleted} closed support request(s).")
