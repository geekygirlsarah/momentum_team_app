from datetime import date, datetime, timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from billing.models import StudentMonthCount
from billing.services import monthly_count_summary, record_student_counts
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Enrollment, Program, Student
from programs.utils.merges import perform_student_merge


class StudentCountTests(TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 15, 17, tzinfo=timezone.utc)
        patcher = patch("django.utils.timezone.now", lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.org = Organization.objects.create(name="Count Org", subdomain="count-org")
        self.program = self._program("Robotics")

    def _program(self, name, organization=None, **kwargs):
        return Program.objects.create(
            name=name, organization=organization or self.org, **kwargs
        )

    def _student(self, first_name="Sam", organization=None, **kwargs):
        return Student.objects.create(
            legal_first_name=first_name,
            last_name="Student",
            organization=organization or self.org,
            **kwargs,
        )

    def _enroll(self, student, program=None, **kwargs):
        program = program or self.program
        return Enrollment.objects.create(
            student=student,
            program=program,
            organization=program.organization,
            **kwargs,
        )

    def _counted(self, month=date(2027, 1, 1), organization=None):
        return set(
            StudentMonthCount.objects.for_organization(organization or self.org)
            .filter(month=month)
            .values_list("student_id", flat=True)
        )

    def test_student_counts_once_and_stays_counted_after_removal(self):
        student = self._student()
        first = self._enroll(student)
        second = self._enroll(student, self._program("Outreach"))

        first.active = False
        first.save(update_fields=["active"])
        second.delete()
        student.delete()

        self.assertEqual(StudentMonthCount.objects.count(), 1)

    def test_inactive_enrollment_is_not_counted(self):
        self._enroll(self._student(), active=False)

        self.assertEqual(self._counted(), set())

    def test_new_month_counts_continuing_students_from_the_daily_job(self):
        student = self._student()
        self._enroll(student)
        self.now = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)

        call_command("record_student_counts", stdout=StringIO())
        call_command("record_student_counts", stdout=StringIO())

        self.assertEqual(self._counted(date(2027, 2, 1)), {student.pk})
        self.assertEqual(StudentMonthCount.objects.count(), 2)

    def test_removal_before_the_daily_job_still_counts_the_new_month(self):
        changed, deleted = self._student("Changed"), self._student("Deleted")
        enrollment = self._enroll(changed)
        other = self._enroll(deleted)
        self.now = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)

        enrollment.active = False
        enrollment.save()
        other.delete()

        self.assertEqual(self._counted(date(2027, 2, 1)), {changed.pk, deleted.pk})

    def test_month_follows_the_organization_time_zone(self):
        self.org.set_setting("time_zone", "America/Los_Angeles")
        self.now = datetime(2027, 2, 1, 5, tzinfo=timezone.utc)

        self._enroll(self._student())

        self.assertEqual(len(self._counted(date(2027, 1, 1))), 1)

    def test_running_program_flag_is_tracked_separately_and_upgraded(self):
        ended = self._program("Ended", end_date=date(2026, 12, 31))
        student = self._student()
        self._enroll(student, ended)
        self._enroll(self._student("Grad", graduated=True))
        self.assertEqual(
            monthly_count_summary(self.org),
            [{"month": date(2027, 1, 1), "total": 2, "running": 0}],
        )

        self._enroll(student)

        self.assertEqual(monthly_count_summary(self.org)[0]["running"], 1)

    def test_dry_run_writes_nothing(self):
        self._enroll(self._student())
        StudentMonthCount.objects.all().delete()
        output = StringIO()

        call_command("record_student_counts", "--dry-run", stdout=output)

        self.assertIn(f"Organization {self.org.pk}: would add 1", output.getvalue())
        self.assertEqual(StudentMonthCount.objects.count(), 0)

    def test_organizations_are_counted_separately(self):
        other = Organization.objects.create(name="Other Org", subdomain="other-org")
        mine, theirs = self._student(), self._student(organization=other)
        self._enroll(mine)
        self._enroll(theirs, self._program("Theirs", other))

        self.assertEqual(record_student_counts(self.org), (0, 0))
        self.assertEqual(self._counted(), {mine.pk})
        self.assertEqual(self._counted(organization=other), {theirs.pk})

    def test_counting_failure_does_not_block_enrollment(self):
        with (
            patch(
                "billing.signals.record_student_counts", side_effect=RuntimeError("no")
            ),
            self.assertLogs("billing.signals", level="ERROR"),
        ):
            self._enroll(self._student())

        self.assertEqual(Enrollment.objects.count(), 1)

    def test_merge_counts_duplicate_students_once_for_the_current_month(self):
        keep, source = self._student("Keep"), self._student("Source")
        self._enroll(keep, self._program("Ended", end_date=date(2026, 12, 31)))
        self._enroll(source)

        perform_student_merge(keep, source)

        self.assertEqual(self._counted(), {keep.pk})
        self.assertTrue(StudentMonthCount.objects.get().in_running_program)

    def test_platform_admin_shows_counts_to_superusers_only(self):
        self._enroll(self._student())
        url = reverse("platform_admin:organization_detail", args=[self.org.pk])
        user = get_user_model().objects.create_user(username="member")
        UserOrganizationMembership.objects.create(
            user=user, organization=self.org, role="LeadMentor"
        )
        scoped_login(self.client, user, organization=self.org)
        self.assertEqual(self.client.get(url).status_code, 302)

        superuser = get_user_model().objects.create_superuser(
            username="root", email="root@example.test", password=None
        )
        scoped_login(self.client, superuser, platform=True)
        response = self.client.get(url)

        self.assertContains(response, "Monthly student counts")
        self.assertContains(response, "January 2027")
