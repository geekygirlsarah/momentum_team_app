from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import models
from django.test import TestCase

from organizations.models import Organization
from programs.models import (
    Adult,
    Enrollment,
    Fee,
    MentorAgreement,
    Payment,
    Program,
    School,
    SlidingScale,
    Student,
)


class SeedMentorAgreementCommandTest(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Other", subdomain="other-team"
        )
        self.other = Organization.objects.get(subdomain="gos")
        self.other_agreement = MentorAgreement.objects.create(
            organization=self.other,
            slug="data-access-policy",
            version=3,
            title="Other agreement",
            content="Other policy",
            effective_date=date.today(),
        )

    def test_seed_and_deactivate_are_scoped_to_the_requested_organization(self):
        with TemporaryDirectory() as directory:
            policy = Path(directory) / "policy.md"
            policy.write_text("Test policy", encoding="utf-8")
            call_command(
                "seed_mentor_agreement",
                "--organization",
                self.organization.subdomain,
                "--file",
                str(policy),
                stdout=StringIO(),
            )
        agreement = MentorAgreement.objects.get(organization=self.organization)
        self.assertEqual(agreement.version, 1)
        self.assertEqual(agreement.content, "Test policy")
        self.assertEqual(
            agreement.title, "Other Mentor Data Access and Safeguarding Agreement"
        )
        self.other_agreement.refresh_from_db()
        self.assertTrue(self.other_agreement.is_active)

        call_command(
            "seed_mentor_agreement",
            "--organization",
            self.organization.subdomain,
            "--deactivate",
            stdout=StringIO(),
        )
        agreement.refresh_from_db()
        self.other_agreement.refresh_from_db()
        self.assertFalse(agreement.is_active)
        self.assertTrue(self.other_agreement.is_active)

    def test_missing_organization_or_policy_is_rejected(self):
        with self.assertRaises(CommandError):
            call_command("seed_mentor_agreement", "--deactivate", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command(
                "seed_mentor_agreement",
                "--organization",
                self.organization.subdomain,
                stdout=StringIO(),
            )
        self.other_agreement.refresh_from_db()
        self.assertTrue(self.other_agreement.is_active)


class SeedDbCommandTest(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")

    def test_seed_db_command(self):
        """The seed command should create a large, varied modern dataset."""
        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )

        today = date.today()
        programs = Program.objects.filter(organization=self.organization)
        schools = School.objects.filter(organization=self.organization)
        adults = Adult.objects.filter(organization=self.organization)
        students = Student.objects.filter(organization=self.organization)
        enrollments = Enrollment.objects.filter(organization=self.organization)

        # Check high-volume core records
        self.assertGreaterEqual(programs.count(), 12)
        self.assertGreaterEqual(schools.count(), 4)
        self.assertGreaterEqual(adults.count(), 18)
        self.assertGreaterEqual(students.count(), 12)
        self.assertGreaterEqual(enrollments.count(), 30)

        # Check program date variety: past, current, and future offerings
        self.assertGreaterEqual(programs.filter(end_date__lt=today).count(), 4)
        self.assertGreaterEqual(
            programs.filter(start_date__lte=today, end_date__gte=today).count(),
            4,
        )
        self.assertGreaterEqual(programs.filter(start_date__gt=today).count(), 4)

        # Check role variety among adults
        self.assertGreaterEqual(adults.filter(is_parent=True).count(), 12)
        self.assertGreaterEqual(adults.filter(is_mentor=True).count(), 4)
        self.assertGreaterEqual(adults.filter(is_alumni=True).count(), 2)

        # Check financial model coverage
        self.assertGreaterEqual(
            Fee.objects.filter(organization=self.organization).count(), 20
        )
        self.assertGreaterEqual(
            Payment.objects.filter(organization=self.organization).count(), 20
        )
        self.assertGreaterEqual(
            SlidingScale.objects.filter(organization=self.organization).count(), 6
        )

        # Ensure payment states include paid-off, partially paid, and unpaid
        balance_profiles = {"paid": 0, "partial": 0, "unpaid": 0}
        for enrollment in enrollments.select_related("student", "program"):
            total_fees = Fee.objects.filter(
                organization=self.organization, program=enrollment.program
            ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0")
            total_payments = Payment.objects.filter(
                organization=self.organization,
                student=enrollment.student,
                program=enrollment.program,
            ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0")

            if total_fees == Decimal("0"):
                continue
            if total_payments == Decimal("0"):
                balance_profiles["unpaid"] += 1
            elif total_payments < total_fees:
                balance_profiles["partial"] += 1
            elif total_payments >= total_fees:
                balance_profiles["paid"] += 1

        self.assertGreater(balance_profiles["paid"], 0)
        self.assertGreater(balance_profiles["partial"], 0)
        self.assertGreater(balance_profiles["unpaid"], 0)

    def test_seed_db_command_is_idempotent(self):
        """Running the command twice should not duplicate seeded entities."""
        from attendance.models import AttendanceEvent, AttendanceSession
        from calendar_feeds.models import CalendarEvent, CalendarFeed
        from outreach.models import OutreachEvent, OutreachMentorSignup, OutreachSignup
        from travel.models import TravelCompetitionRSVP, TravelEvent, TravelSignup

        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )
        first_counts = {
            "programs": Program.objects.filter(organization=self.organization).count(),
            "schools": School.objects.filter(organization=self.organization).count(),
            "adults": Adult.objects.filter(organization=self.organization).count(),
            "students": Student.objects.filter(organization=self.organization).count(),
            "enrollments": Enrollment.objects.filter(
                organization=self.organization
            ).count(),
            "fees": Fee.objects.filter(organization=self.organization).count(),
            "payments": Payment.objects.filter(organization=self.organization).count(),
            "sliding_scales": SlidingScale.objects.filter(
                organization=self.organization
            ).count(),
            "attendance_events": AttendanceEvent.objects.filter(
                organization=self.organization
            ).count(),
            "attendance_sessions": AttendanceSession.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_events": OutreachEvent.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_signups": OutreachSignup.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_mentor_signups": OutreachMentorSignup.objects.filter(
                organization=self.organization
            ).count(),
            "travel_events": TravelEvent.objects.filter(
                organization=self.organization
            ).count(),
            "travel_signups": TravelSignup.objects.filter(
                organization=self.organization
            ).count(),
            "competition_rsvps": TravelCompetitionRSVP.objects.filter(
                organization=self.organization
            ).count(),
            "calendar_feeds": CalendarFeed.objects.filter(
                organization=self.organization
            ).count(),
            "calendar_events": CalendarEvent.objects.filter(
                organization=self.organization
            ).count(),
        }

        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )
        second_counts = {
            "programs": Program.objects.filter(organization=self.organization).count(),
            "schools": School.objects.filter(organization=self.organization).count(),
            "adults": Adult.objects.filter(organization=self.organization).count(),
            "students": Student.objects.filter(organization=self.organization).count(),
            "enrollments": Enrollment.objects.filter(
                organization=self.organization
            ).count(),
            "fees": Fee.objects.filter(organization=self.organization).count(),
            "payments": Payment.objects.filter(organization=self.organization).count(),
            "sliding_scales": SlidingScale.objects.filter(
                organization=self.organization
            ).count(),
            "attendance_events": AttendanceEvent.objects.filter(
                organization=self.organization
            ).count(),
            "attendance_sessions": AttendanceSession.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_events": OutreachEvent.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_signups": OutreachSignup.objects.filter(
                organization=self.organization
            ).count(),
            "outreach_mentor_signups": OutreachMentorSignup.objects.filter(
                organization=self.organization
            ).count(),
            "travel_events": TravelEvent.objects.filter(
                organization=self.organization
            ).count(),
            "travel_signups": TravelSignup.objects.filter(
                organization=self.organization
            ).count(),
            "competition_rsvps": TravelCompetitionRSVP.objects.filter(
                organization=self.organization
            ).count(),
            "calendar_feeds": CalendarFeed.objects.filter(
                organization=self.organization
            ).count(),
            "calendar_events": CalendarEvent.objects.filter(
                organization=self.organization
            ).count(),
        }

        self.assertEqual(first_counts, second_counts)

    def test_seed_db_includes_attendance_outreach_and_travel_samples(self):
        from attendance.models import AttendanceEvent, AttendanceSession
        from outreach.models import OutreachEvent, OutreachSignup
        from travel.models import TravelCompetitionRSVP, TravelEvent, TravelSignup

        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )

        self.assertGreaterEqual(
            AttendanceEvent.objects.filter(organization=self.organization).count(), 10
        )
        self.assertGreaterEqual(
            AttendanceSession.objects.filter(organization=self.organization).count(), 6
        )
        self.assertGreaterEqual(
            OutreachEvent.objects.filter(organization=self.organization).count(), 2
        )
        self.assertGreaterEqual(
            OutreachSignup.objects.filter(organization=self.organization).count(), 3
        )
        self.assertGreaterEqual(
            TravelEvent.objects.filter(organization=self.organization).count(), 2
        )
        self.assertGreaterEqual(
            TravelSignup.objects.filter(organization=self.organization).count(), 4
        )
        self.assertEqual(
            TravelCompetitionRSVP.objects.filter(
                organization=self.organization
            ).count(),
            2,
        )

        student_emails = list(
            Student.objects.filter(organization=self.organization).values_list(
                "personal_email", flat=True
            )
        )
        adult_emails = list(
            Adult.objects.filter(organization=self.organization).values_list(
                "personal_email", flat=True
            )
        )
        all_emails = student_emails + adult_emails
        self.assertEqual(len(all_emails), len(set(all_emails)))
        self.assertTrue(
            all(
                email.startswith("swithee+seed-") and email.endswith("@andrew.cmu.edu")
                for email in all_emails
            )
        )

    def test_seed_db_remains_idempotent_when_run_on_a_later_date(self):
        from attendance.models import AttendanceEvent, AttendanceSession
        from outreach.models import OutreachShift, OutreachSignup
        from travel.models import TravelDeparture, TravelEvent, TravelSignup

        models_to_count = (
            AttendanceEvent,
            AttendanceSession,
            OutreachShift,
            OutreachSignup,
            TravelDeparture,
            TravelEvent,
            TravelSignup,
        )

        def counts():
            return tuple(
                model.objects.filter(organization=self.organization).count()
                for model in models_to_count
            )

        first_date = date(date.today().year, 6, 1)
        next_date = first_date + timedelta(days=1)

        class FirstDay(date):
            @classmethod
            def today(cls):
                return first_date

        class Tomorrow(date):
            @classmethod
            def today(cls):
                return next_date

        with patch("programs.management.commands.seed_db.date", FirstDay):
            call_command(
                "seed_db",
                "--organization",
                self.organization.subdomain,
                stdout=StringIO(),
            )
        first_counts = counts()

        with patch("programs.management.commands.seed_db.date", Tomorrow):
            call_command(
                "seed_db",
                "--organization",
                self.organization.subdomain,
                stdout=StringIO(),
            )

        self.assertEqual(first_counts, counts())
        travel_event = TravelEvent.objects.get(
            organization=self.organization,
            name="Seed Regional Robotics Championship",
        )
        self.assertEqual(travel_event.start_date, next_date + timedelta(days=45))
        departure = TravelDeparture.objects.get(
            organization=self.organization, event=travel_event
        )
        self.assertEqual(departure.leave_date, next_date + timedelta(days=45))
        upcoming_shift = OutreachShift.objects.get(
            organization=self.organization,
            event__name="Upcoming Robotics Workshop",
        )
        self.assertEqual(upcoming_shift.date, next_date + timedelta(days=14))
        latest_session = AttendanceSession.objects.filter(
            organization=self.organization
        ).latest("check_in")
        self.assertEqual(latest_session.check_in.date(), next_date - timedelta(days=1))

    def test_seed_db_handles_legacy_duplicate_outreach_shifts(self):
        from outreach.models import OutreachEvent, OutreachShift

        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )
        event = OutreachEvent.objects.get(
            organization=self.organization, name="Upcoming Robotics Workshop"
        )
        shift = OutreachShift.objects.filter(
            organization=self.organization, event=event
        ).first()
        OutreachShift.objects.create(
            organization=self.organization,
            event=event,
            date=shift.date - timedelta(days=1),
            start_time=shift.start_time,
            end_time=shift.end_time,
            max_champions=shift.max_champions,
            max_helpers=shift.max_helpers,
        )
        shift_count = OutreachShift.objects.filter(
            organization=self.organization, event=event
        ).count()
        next_date = date.today() + timedelta(days=1)

        class Tomorrow(date):
            @classmethod
            def today(cls):
                return next_date

        with patch("programs.management.commands.seed_db.date", Tomorrow):
            call_command(
                "seed_db",
                "--organization",
                self.organization.subdomain,
                stdout=StringIO(),
            )

        self.assertEqual(
            OutreachShift.objects.filter(
                organization=self.organization, event=event
            ).count(),
            shift_count,
        )
        self.assertTrue(
            OutreachShift.objects.filter(
                organization=self.organization,
                event=event,
                date=next_date + timedelta(days=14),
            ).exists()
        )

    def test_seed_db_requires_explicit_organization(self):
        with self.assertRaises(CommandError):
            call_command("seed_db", stdout=StringIO())

    def test_seed_db_rejects_unknown_organization(self):
        with self.assertRaises(CommandError):
            call_command(
                "seed_db", "--organization", "does-not-exist", stdout=StringIO()
            )

    def test_seed_db_does_not_update_another_organizations_program(self):
        other_organization = Organization.objects.create(
            name="Another organization", subdomain="another-organization"
        )
        name = f"Girls of Steel FRC {date.today().year}"
        other_program = Program.objects.create(
            organization=other_organization,
            name=name,
            description="Keep this tenant's record unchanged.",
        )

        call_command(
            "seed_db", "--organization", self.organization.subdomain, stdout=StringIO()
        )

        other_program.refresh_from_db()
        self.assertEqual(
            other_program.description, "Keep this tenant's record unchanged."
        )
        self.assertTrue(
            Program.objects.filter(
                organization=self.organization,
                name=name,
            ).exists()
        )


class GetProgramEmailsCommandTest(TestCase):
    def setUp(self):
        self.program = Program.objects.create(name="Summer Robotics")
        self.out = StringIO()

        # Students
        self.student_with_personal = Student.objects.create(
            legal_first_name="Alice",
            last_name="Student",
            personal_email="alice@example.com",
        )
        self.student_andrew_only = Student.objects.create(
            legal_first_name="Bob",
            last_name="Student",
            andrew_email="bob@andrew.cmu.edu",
        )
        self.student_no_email = Student.objects.create(
            legal_first_name="Charlie",
            last_name="Student",
        )
        self.graduate = Student.objects.create(
            legal_first_name="Dana",
            last_name="Grad",
            personal_email="dana@example.com",
            graduated=True,
        )

        # Enroll active students (not the graduate)
        Enrollment.objects.create(
            student=self.student_with_personal, program=self.program
        )
        Enrollment.objects.create(
            student=self.student_andrew_only, program=self.program
        )
        Enrollment.objects.create(student=self.student_no_email, program=self.program)

        # Parents
        self.parent_active = Adult.objects.create(
            preferred_first_name="Eve",
            last_name="Parent",
            personal_email="eve@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        self.parent_no_updates = Adult.objects.create(
            legal_first_name="Frank",
            last_name="Parent",
            personal_email="frank@example.com",
            is_parent=True,
            email_updates=False,
            login_enabled=True,
        )
        self.parent_inactive = Adult.objects.create(
            legal_first_name="Grace",
            last_name="Parent",
            personal_email="grace@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=False,
        )

        # Link parents to active students
        self.parent_active.students.add(self.student_with_personal)
        self.parent_no_updates.students.add(self.student_with_personal)
        self.parent_inactive.students.add(self.student_with_personal)

        # Mentors
        self.mentor = Adult.objects.create(
            preferred_first_name="Hank",
            last_name="Mentor",
            andrew_email="hank@andrew.cmu.edu",
            is_mentor=True,
            login_enabled=True,
        )
        self.mentor_inactive = Adult.objects.create(
            legal_first_name="Iris",
            last_name="Mentor",
            personal_email="iris@example.com",
            is_mentor=True,
            mentor_active=False,
            login_enabled=False,
        )

    def test_students_flag(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--students",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertIn("alice@example.com", emails)
        self.assertIn("bob@andrew.cmu.edu", emails)
        self.assertNotIn("dana@example.com", emails)  # graduated

    def test_parents_flag(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--parents",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertIn("eve@example.com", emails)
        self.assertNotIn("frank@example.com", emails)  # email_updates=False
        self.assertNotIn("grace@example.com", emails)  # login_enabled=False

    def test_mentors_flag(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--mentors",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertIn("hank@andrew.cmu.edu", emails)
        self.assertNotIn("iris@example.com", emails)  # inactive

    def test_multiple_groups(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--students",
            "--parents",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertIn("alice@example.com", emails)
        self.assertIn("eve@example.com", emails)
        self.assertNotIn("hank@andrew.cmu.edu", emails)

    def test_no_recipients(self):
        # Empty program, no flags — warns about no addresses
        program = Program.objects.create(name="Empty Program")
        call_command(
            "get_program_emails",
            "--program-id",
            program.pk,
            "--students",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        self.assertIn("No email addresses found", output)

    def test_deduplicates_emails(self):
        # Student and parent share the same email
        self.student_with_personal.personal_email = "shared@example.com"
        self.student_with_personal.save()
        self.parent_active.personal_email = "shared@example.com"
        self.parent_active.save()

        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--students",
            "--parents",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertEqual(emails.count("shared@example.com"), 1)

    def test_output_is_comma_separated(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            "--students",
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        self.assertIn(",", output)  # multiple students → comma-separated

    def test_program_id_required(self):
        with self.assertRaises(CommandError):
            call_command("get_program_emails", stdout=self.out)

    def test_no_group_flag_warns(self):
        call_command(
            "get_program_emails",
            "--program-id",
            self.program.pk,
            stdout=self.out,
        )
        output = self.out.getvalue().strip()
        self.assertIn("No recipient groups specified", output)
