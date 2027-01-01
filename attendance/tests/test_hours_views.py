import csv
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client, RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceSession
from attendance.views.hours_chart import student_attendance_export_view
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import Adult, Enrollment, Program, RolePermission, Student

from .base import (
    make_lead_mentor_user,
    make_mentor_user,
    make_parent_user,
    make_program,
    make_student,
    scoped_test_login,
)


class StudentAttendanceExportTests(TestCase):
    def setUp(self):
        self.program = make_program(name="Current")
        self.org = self.program.organization
        update_organization_settings(self.org, {"time_zone": "America/New_York"})
        self.past = make_program(
            name="Past",
            active=False,
            start_date=timezone.now().date() - timedelta(days=800),
            end_date=timezone.now().date() - timedelta(days=400),
        )
        self.user = User.objects.create_user(username="own_attendance")
        self.student = make_student(
            user=self.user, legal_first_name="Legal", preferred_first_name="Alice"
        )
        for program in (self.program, self.past):
            Enrollment.objects.create(
                student=self.student, program=program, active=True
            )
        self.other = make_student(preferred_first_name="Other", last_name="Person")
        self.start = datetime(2025, 3, 9, 6, 30, tzinfo=datetime_timezone.utc)
        self.end = datetime(2025, 3, 9, 7, 30, tzinfo=datetime_timezone.utc)
        for program, student in (
            (self.program, self.student),
            (self.past, self.student),
            (self.program, self.other),
        ):
            AttendanceSession.objects.create(
                organization=self.org,
                program=program,
                student=student,
                check_in=self.start,
                check_out=self.end,
            )
        AttendanceSession.objects.create(
            organization=self.org,
            program=self.past,
            student=self.student,
            check_in=self.end,
        )
        self.url = reverse("student_attendance_export")
        scoped_test_login(
            self.client, self.user, host=f"{self.org.subdomain}.localhost"
        )

    def test_self_export_includes_past_programs_and_respects_selection(self):
        foreign_org = Organization.objects.create(
            name="Other export org", subdomain="other-student-export"
        )
        foreign_program = Program.objects.create(
            organization=foreign_org, name="Foreign"
        )
        for organization, program in (
            (foreign_org, self.program),
            (self.org, foreign_program),
        ):
            AttendanceSession.objects.create(
                organization=organization,
                program=program,
                student=self.student,
                check_in=self.start,
                check_out=self.end,
            )
        response = self.client.get(self.url, {"student_id": self.other.pk})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        rows = list(csv.reader(StringIO(response.content.decode())))
        self.assertEqual(
            rows[0],
            ["First name", "Last name", "Check-in", "Check-out", "Duration (minutes)"],
        )
        self.assertEqual(
            rows[1:],
            [
                ["Alice", "Student", "2025-03-09 01:30", "2025-03-09 03:30", "60"],
                ["Alice", "Student", "2025-03-09 01:30", "2025-03-09 03:30", "60"],
                ["Alice", "Student", "2025-03-09 03:30", "", ""],
            ],
        )
        selected = self.client.get(self.url, {"program_id": self.past.pk})
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(len(list(csv.reader(StringIO(selected.content.decode())))), 3)
        self.assertRedirects(
            self.client.get(self.url, {"program_id": foreign_program.pk}),
            reverse("home"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.get(self.url, {"program_id": "9" * 30}).status_code, 400
        )
        page = self.client.get(
            reverse("student_hours", args=[self.student.pk]),
            {"program_id": self.past.pk},
        )
        self.assertContains(page, f"{self.url}?program_id={self.past.pk}")

    def test_only_the_student_can_download_their_own_records(self):
        page_url = reverse("student_hours", args=[self.student.pk])
        parent = make_parent_user()
        parent.adult_profile.students.add(self.student)
        scoped_test_login(self.client, parent)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(self.client.get(page_url), self.url)
        scoped_test_login(self.client, make_lead_mentor_user())
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(self.client.get(page_url), self.url)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_self_export_requires_organization_context(self):
        request = RequestFactory().get(self.url)
        request.user = self.user
        request.organization = None
        with self.assertRaises(PermissionDenied):
            student_attendance_export_view(request)


class StudentHoursViewTests(TestCase):
    """Tests for the student/parent attendance hours visualization page."""

    def setUp(self):
        self.client = Client()
        self.program = make_program(
            name="Fall Bot",
            start_date=timezone.now().date() - timedelta(days=60),
        )
        self.student = make_student(preferred_first_name="Alice", last_name="Smith")
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )
        self.url = reverse("student_hours", args=[self.student.pk])

        # Create some attendance sessions
        now = timezone.now()
        for i in range(5):
            check_in = now - timedelta(days=i * 7, hours=3)
            check_out = check_in + timedelta(hours=2)
            AttendanceSession.objects.create(
                program=self.program,
                student=self.student,
                check_in=check_in,
                check_out=check_out,
                duration_minutes=120,
            )

        # Lead mentor user (can see all)
        self.lead_user = make_lead_mentor_user()
        scoped_test_login(self.client, self.lead_user)

    def test_lead_mentor_can_access(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alice Smith")

    def test_weekly_chart_query_count_does_not_grow_with_weeks(self):
        self.program.start_date = timezone.localdate() - timedelta(days=7)
        self.program.save(update_fields=["start_date"])
        with CaptureQueriesContext(connection) as short_queries:
            short_response = self.client.get(self.url)
        self.program.start_date -= timedelta(days=7 * 30)
        self.program.save(update_fields=["start_date"])
        with CaptureQueriesContext(connection) as long_queries:
            long_response = self.client.get(self.url)
        self.assertEqual(short_response.status_code, 200)
        self.assertEqual(long_response.status_code, 200)
        self.assertEqual(len(short_queries), len(long_queries))

    def test_weekly_chart_overlaps_open_sessions_and_dst(self):
        AttendanceSession.objects.filter(student=self.student).delete()
        self.program.start_date = datetime(2025, 3, 3).date()
        self.program.save(update_fields=["start_date"])
        utc = datetime_timezone.utc
        for check_in, check_out in [
            (
                datetime(2025, 3, 3, 4, tzinfo=utc),
                datetime(2025, 3, 3, 7, tzinfo=utc),
            ),
            (
                datetime(2025, 3, 10, 3, tzinfo=utc),
                datetime(2025, 3, 10, 6, tzinfo=utc),
            ),
            (datetime(2025, 3, 10, 5, tzinfo=utc), None),
        ]:
            AttendanceSession.objects.create(
                program=self.program,
                student=self.student,
                check_in=check_in,
                check_out=check_out,
            )
        now = datetime(2025, 3, 11, 5, tzinfo=utc)
        with (
            timezone.override(ZoneInfo("America/New_York")),
            mock.patch("django.utils.timezone.now", return_value=now),
        ):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["chart_labels"], ["Mar 03", "Mar 10"])
        self.assertEqual(response.context["chart_data"], [3.0, 29.0])

    def test_weekly_chart_respects_program_and_organization(self):
        AttendanceSession.objects.filter(student=self.student).delete()
        now = timezone.now()
        other_program = make_program(name="Other", start_date=self.program.start_date)
        Enrollment.objects.create(
            student=self.student, program=other_program, active=True
        )
        foreign_org = Organization.objects.create(
            name="Foreign", subdomain="hours-foreign"
        )
        foreign_program = Program.objects.create(
            organization=foreign_org, name="Foreign"
        )
        for program, organization, hours in [
            (self.program, self.program.organization, 1),
            (other_program, other_program.organization, 2),
            (foreign_program, foreign_org, 4),
            (foreign_program, self.program.organization, 8),
        ]:
            AttendanceSession.objects.create(
                organization=organization,
                program=program,
                student=self.student,
                check_in=now - timedelta(hours=hours),
                check_out=now,
            )
        all_response = self.client.get(self.url)
        selected_response = self.client.get(self.url, {"program_id": self.program.pk})
        foreign_response = self.client.get(self.url, {"program_id": foreign_program.pk})
        self.assertEqual(all_response.status_code, 200)
        self.assertEqual(all_response.context["chart_data"][-1], 3.0)
        self.assertEqual(selected_response.context["chart_data"][-1], 1.0)
        self.assertIsNone(foreign_response.context["selected_program"])
        self.assertEqual(foreign_response.context["chart_data"][-1], 3.0)

    def test_student_can_access_own_page(self):
        user = User.objects.create_user(
            username="alice", password="password123"  # nosec B106
        )
        self.student.user = user
        self.student.save(update_fields=["user"])
        self.student.refresh_from_db()
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.program.organization,
            defaults={"role": "Student", "is_active": True},
        )
        scoped_test_login(self.client, user, organization=self.program.organization)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_student_cannot_access_other_student(self):
        other_student = make_student(preferred_first_name="Bob", last_name="Jones")
        other_url = reverse("student_hours", args=[other_student.pk])
        user = User.objects.create_user(
            username="alice2", password="password123"  # nosec B106
        )
        self.student.user = user
        self.student.save(update_fields=["user"])
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.program.organization,
            defaults={"role": "Student", "is_active": True},
        )
        scoped_test_login(self.client, user, organization=self.program.organization)
        response = self.client.get(other_url)
        self.assertEqual(response.status_code, 302)

    def test_parent_can_access_child_page(self):
        parent_user = make_parent_user(username="parent1")
        adult = Adult.objects.get(user=parent_user)
        adult.students.add(self.student)
        scoped_test_login(self.client, parent_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alice Smith")

    def test_parent_cannot_access_other_student(self):
        other_student = make_student(preferred_first_name="Carol", last_name="Lee")
        other_url = reverse("student_hours", args=[other_student.pk])
        parent_user = make_parent_user(username="parent2")
        adult = Adult.objects.get(user=parent_user)
        adult.students.add(self.student)
        scoped_test_login(self.client, parent_user)
        response = self.client.get(other_url)
        self.assertEqual(response.status_code, 302)

    def test_unauthenticated_redirects_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_program_filter(self):
        other_program = make_program(
            name="Spring Bot",
            start_date=timezone.now().date() - timedelta(days=30),
        )
        Enrollment.objects.create(
            student=self.student, program=other_program, active=True
        )
        # Add a session to the other program
        now = timezone.now()
        AttendanceSession.objects.create(
            program=other_program,
            student=self.student,
            check_in=now - timedelta(days=5, hours=2),
            check_out=now - timedelta(days=5),
            duration_minutes=120,
        )

        # Without filter: both programs' sessions
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        # With filter: only the other program
        url_filtered = f"{self.url}?program_id={other_program.pk}"
        response = self.client.get(url_filtered)
        self.assertEqual(response.status_code, 200)

    def test_stats_displayed(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("Total Hours", content)
        self.assertIn("Avg Hours / Week", content)
        self.assertIn("Weeks Elapsed", content)

    def test_chart_data_in_template(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("cumulativeChart", content)
        self.assertIn("var labels", content)
        self.assertIn("var data", content)

    def test_calendar_rendered(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("cal-grid", content)
        now = timezone.localtime()
        month_names = [
            "",
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ]
        self.assertIn(month_names[now.month], content)

    def test_calendar_defaults_to_local_month_near_utc_boundary(self):
        """The calendar must default to the *local* month, not UTC's.

        Regresses a bug where the page used ``timezone.now()`` (UTC) for the
        default month/year while the calendar is displayed in the local
        timezone (America/New_York). In the first hours of a new month, UTC is
        already in the new month while local time is still the previous one,
        which made the calendar show the wrong month depending on when the
        test ran. We freeze "now" at such a boundary so the assertion is
        deterministic regardless of the real clock.
        """
        # 2026-09-01 00:30 UTC == 2026-08-31 20:30 America/New_York, so UTC is
        # September while local is August — exactly the crossing that used to
        # break the calendar.
        frozen_utc = timezone.make_aware(datetime(2026, 9, 1, 0, 30), timezone.UTC)
        with mock.patch("django.utils.timezone.now", return_value=frozen_utc):
            response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("August", content)
        self.assertNotIn("September", content)

    def test_calendar_navigation(self):
        now = timezone.localtime()
        # Go to previous month
        prev_month = now.month - 1 if now.month > 1 else 12
        prev_year = now.year if now.month > 1 else now.year - 1
        url = f"{self.url}?cal_month={prev_month}&cal_year={prev_year}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        month_names = [
            "",
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ]
        self.assertIn(month_names[prev_month], response.content.decode())

    def test_empty_state(self):
        empty_student = make_student(preferred_first_name="Empty", last_name="Student")
        url = reverse("student_hours", args=[empty_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("cumulativeChart", content)

    def test_attendance_disabled_program_excluded(self):
        no_att_program = make_program(name="No Attendance", active=True)
        Enrollment.objects.create(
            student=self.student, program=no_att_program, active=True
        )
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertNotIn(
            "No Attendance",
            content.split("program_id")[0] if "program_id" in content else content,
        )


class ProgramHoursViewTests(TestCase):
    """Tests for the mentor program attendance dashboard.

    The program-hours URL now redirects to the global attendance-hours-chart
    page with ``program_id`` pre-selected, so both entry points share the
    same template and feature set.
    """

    def setUp(self):
        self.client = Client()
        self.program = make_program(
            name="Fall Bot",
            start_date=timezone.now().date() - timedelta(days=60),
        )
        self.student1 = make_student(preferred_first_name="Alice", last_name="Smith")
        self.student2 = make_student(preferred_first_name="Bob", last_name="Jones")
        Enrollment.objects.create(
            student=self.student1, program=self.program, active=True
        )
        Enrollment.objects.create(
            student=self.student2, program=self.program, active=True
        )
        self.url = reverse("program_hours", args=[self.program.pk])
        self.chart_url = reverse("attendance_hours_chart")
        self.program_chart_url = f"{self.chart_url}?program_id={self.program.pk}"

        # Create sessions
        now = timezone.now()
        for student in [self.student1, self.student2]:
            for i in range(3):
                check_in = now - timedelta(days=i * 7, hours=3)
                check_out = check_in + timedelta(hours=2)
                AttendanceSession.objects.create(
                    program=self.program,
                    student=student,
                    check_in=check_in,
                    check_out=check_out,
                    duration_minutes=120,
                )

        # Mentor user
        self.mentor_user = make_mentor_user()
        scoped_test_login(self.client, self.mentor_user)

    def test_redirects_to_hours_chart(self):
        """program_hours/<pk>/ redirects to hours-chart/?program_id=<pk>."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/attendance/hours-chart/", response.url)
        self.assertIn(f"program_id={self.program.pk}", response.url)

    def test_mentor_can_access_via_redirect(self):
        response = self.client.get(self.url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Fall Bot")

    def test_lead_mentor_can_access_via_redirect(self):
        lead_mentor = make_lead_mentor_user()
        scoped_test_login(self.client, lead_mentor)
        response = self.client.get(self.url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Fall Bot")

    def test_unauthenticated_redirects_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_attendance_disabled_program(self):
        from programs.models import Program as ProgramModel

        no_att = ProgramModel.objects.create(
            name="No Attendance",
            active=True,
            start_date=timezone.now().date(),
            end_date=timezone.now().date() + timedelta(days=365),
        )
        url = reverse("program_hours", args=[no_att.pk])
        response = self.client.get(url)
        # Redirects to hours-chart; the program won't appear in the
        # attendance-enabled dropdown but the page still loads.
        self.assertEqual(response.status_code, 302)
        final = self.client.get(url, follow=True)
        self.assertEqual(final.status_code, 200)

    def test_bar_chart_rendered_via_redirect(self):
        response = self.client.get(self.url, follow=True)
        content = response.content.decode()
        self.assertIn("studentHoursChart", content)
        self.assertIn("var labels", content)

    def test_student_list_displayed_via_redirect(self):
        response = self.client.get(self.url, follow=True)
        content = response.content.decode()
        self.assertIn("Alice Smith", content)
        self.assertIn("Bob Jones", content)
        self.assertIn("Total Hours", content)

    def test_student_list_sorted_by_hours_via_redirect(self):
        # Give Alice more hours
        now = timezone.now()
        for i in range(5):
            check_in = now - timedelta(days=100 + i, hours=3)
            check_out = check_in + timedelta(hours=2)
            AttendanceSession.objects.create(
                program=self.program,
                student=self.student1,
                check_in=check_in,
                check_out=check_out,
                duration_minutes=120,
            )
        response = self.client.get(self.url, follow=True)
        content = response.content.decode()
        alice_pos = content.find("Alice Smith")
        bob_pos = content.find("Bob Jones")
        self.assertGreater(alice_pos, -1)
        self.assertGreater(bob_pos, -1)
        self.assertLess(alice_pos, bob_pos)

    def test_view_hours_link_to_student_hours_via_redirect(self):
        response = self.client.get(self.url, follow=True)
        content = response.content.decode()
        self.assertIn(reverse("student_hours", args=[self.student1.pk]), content)
        self.assertIn(reverse("student_hours", args=[self.student2.pk]), content)

    def test_empty_program_via_redirect(self):
        empty_program = make_program(name="Empty Program", active=True)
        url = reverse("program_hours", args=[empty_program.pk])
        response = self.client.get(url, follow=True)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("No attendance data", content)

    def test_program_dates_displayed_via_redirect(self):
        response = self.client.get(self.url, follow=True)
        content = response.content.decode()
        self.assertIn(self.program.start_date.isoformat(), content)
