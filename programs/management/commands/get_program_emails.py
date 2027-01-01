from django.core.management.base import BaseCommand, CommandError

from programs.models import Adult, Enrollment, Program, Student


class Command(BaseCommand):
    help = (
        "Collect email addresses for a program's recipients so they can be "
        "pasted into a BCC field. Mirrors the recipient logic used by the "
        "ProgramEmailView."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--program-id",
            type=int,
            required=True,
            help="Primary key of the program to collect emails for.",
        )
        parser.add_argument(
            "--students",
            action="store_true",
            help="Include active, non-graduated students enrolled in the program.",
        )
        parser.add_argument(
            "--parents",
            action="store_true",
            help=(
                "Include parents/guardians of active students in the program "
                "who have opted in to email updates."
            ),
        )
        parser.add_argument(
            "--mentors",
            action="store_true",
            help="Include all active mentors (not scoped to the program).",
        )
        parser.add_argument(
            "--team-id",
            type=int,
            action="append",
            dest="team_ids",
            help="Optionally filter to students on specific team IDs (can be repeated).",
        )
        parser.add_argument(
            "--group-id",
            type=int,
            action="append",
            dest="group_ids",
            help="Optionally filter to students in specific group IDs (can be repeated).",
        )

    def handle(self, *args, **options):
        program_id = options["program_id"]
        try:
            program = Program.objects.get(pk=program_id)
        except Program.DoesNotExist:
            raise CommandError(f"Program with id {program_id} does not exist.")

        recipient_groups = []
        if options["students"]:
            recipient_groups.append("students")
        if options["parents"]:
            recipient_groups.append("parents")
        if options["mentors"]:
            recipient_groups.append("mentors")

        if not recipient_groups:
            self.stdout.write(
                "No recipient groups specified. Use --students, --parents, or --mentors."
            )
            return

        enrollments = Enrollment.objects.filter(
            program=program,
            active=True,
            student__graduated=False,
        )
        if options.get("team_ids"):
            enrollments = enrollments.filter(team_id__in=options["team_ids"])
        if options.get("group_ids"):
            enrollments = enrollments.filter(
                groups__id__in=options["group_ids"], groups__program=program
            ).distinct()

        filtered_student_ids = enrollments.values_list("student_id", flat=True)

        recipients = set()

        if "students" in recipient_groups:
            for student in Student.objects.filter(
                id__in=filtered_student_ids
            ).distinct():
                if student.personal_email:
                    recipients.add(student.personal_email)
                elif student.org_email:
                    recipients.add(student.org_email)

        if "parents" in recipient_groups:
            for parent in Adult.objects.filter(
                students__id__in=filtered_student_ids,
                email_updates=True,
                login_enabled=True,
            ).distinct():
                email_address = parent.personal_email or parent.org_email
                if email_address:
                    recipients.add(email_address)

        if "mentors" in recipient_groups:
            for mentor in Adult.objects.filter(is_mentor=True, mentor_active=True):
                email_address = mentor.personal_email or mentor.org_email
                if email_address:
                    recipients.add(email_address)

        if not recipients:
            self.stdout.write(
                f"No email addresses found for {program.name} with the selected groups."
            )
            return

        self.stdout.write(", ".join(sorted(recipients)))
