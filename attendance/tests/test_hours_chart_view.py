import csv
import json
from datetime import date, datetime, time, timedelta
from io import StringIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceSession
from attendance.views.hours_chart import attendance_program_export_view
from organizations.models import Organization
from organizations.utils import update_organization_settings
from outreach.models import OutreachSignup
from outreach.tests.factories import create_outreach_event
from programs.models import (
    Adult,
    Enrollment,
    Program,
    ProgramFeature,
    RolePermission,
    Student,
)

from .base import (
    make_lead_mentor_user,
    make_mentor_user,
    make_parent_user,
    make_program,
    make_student,
    scoped_test_login,
)


@override_settings(MOMENTUM_ROOT_DOMAIN="localhost", ALLOWED_HOSTS=["*"])
class ProgramAttendanceExportTests(TestCase):
    def setUp(self):
        clock = patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 3, 8, 12, tzinfo=ZoneInfo("UTC")),
        )
        clock.start()
        self.addCleanup(clock.stop)
        self.program = make_program(
            name="Export Program",
            start_date=date(2026, 3, 7),
            end_date=date(2026, 3, 9),
        )
        self.org = self.program.organization
        update_organization_settings(self.org, {"time_zone": "America/New_York"})
        self.zone = ZoneInfo("America/New_York")
        self.student = make_student(
            legal_first_name="Private Legal",
            preferred_first_name="Alice",
            last_name="Smith",
            personal_email="private@example.test",
        )
        self.other_student = make_student(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
        )
        for student in (self.student, self.other_student):
            Enrollment.objects.create(
                student=student, program=self.program, active=True
            )
        self.mentor = make_mentor_user()
        RolePermission.objects.create(
            organization=self.org,
            role="Mentor",
            section="attendance_export",
            can_read=True,
            can_write=False,
        )
        scoped_test_login(
            self.client, self.mentor, host=f"{self.org.subdomain}.localhost"
        )
        self.url = reverse("attendance_program_export", args=[self.program.pk])

    def timestamp(self, day, hour, minute=0):
        return datetime(2026, 3, day, hour, minute, tzinfo=self.zone)

    def session(self, student, check_in, check_out, **kwargs):
        return AttendanceSession.objects.create(
            organization=self.org,
            program=self.program,
            student=student,
            check_in=check_in,
            check_out=check_out,
            **kwargs,
        )

    def test_mentor_export_contains_only_names_and_program_window_attendance(self):
        self.session(self.student, self.timestamp(7, 9), self.timestamp(7, 11))
        self.session(self.other_student, self.timestamp(6, 23), self.timestamp(7, 1))
        self.session(self.student, self.timestamp(9, 23), self.timestamp(10, 1))
        self.session(self.other_student, self.timestamp(8, 10), None)
        self.session(self.student, self.timestamp(6, 8), self.timestamp(6, 9))
        self.session(self.student, self.timestamp(10, 1), self.timestamp(10, 2))
        AttendanceSession.objects.create(
            organization=self.org,
            program=self.program,
            visitor_name="Private Visitor",
            check_in=self.timestamp(7, 9),
            check_out=self.timestamp(7, 10),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        rows = list(csv.reader(StringIO(response.content.decode())))
        self.assertEqual(
            rows[0],
            ["First name", "Last name", "Check-in", "Check-out", "Duration (minutes)"],
        )
        self.assertEqual(
            rows[1:],
            [
                ["Bob", "Jones", "2026-03-07 00:00", "2026-03-07 01:00", "60"],
                ["Alice", "Smith", "2026-03-07 09:00", "2026-03-07 11:00", "120"],
                ["Bob", "Jones", "2026-03-08 10:00", "", ""],
                ["Alice", "Smith", "2026-03-09 23:00", "2026-03-10 00:00", "60"],
            ],
        )
        self.assertNotContains(response, "Private Legal")
        self.assertNotContains(response, "private@example.test")
        self.assertNotContains(response, "Private Visitor")

    def test_export_rejects_other_roles_and_revoked_attendance_permission(self):
        parent = make_parent_user()
        scoped_test_login(self.client, parent)
        self.assertEqual(self.client.get(self.url).status_code, 403)

        student_user = User.objects.create_user(username="student")
        make_student(user=student_user)
        scoped_test_login(self.client, student_user, organization=self.org)
        self.assertEqual(self.client.get(self.url).status_code, 403)

        scoped_test_login(self.client, self.mentor)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        updated = RolePermission.objects.filter(
            organization=self.org, role="Mentor", section="attendance"
        ).update(can_read=False)
        self.assertEqual(updated, 1)
        self.assertEqual(self.client.get(self.url).status_code, 403)

        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_lead_mentor_can_export(self):
        lead = make_lead_mentor_user()
        scoped_test_login(self.client, lead)
        RolePermission.objects.filter(
            organization=self.org, role="Mentor", section="attendance_export"
        ).update(can_read=False)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_mentor_export_requires_organization_export_permission(self):
        permission = RolePermission.objects.get(
            organization=self.org, role="Mentor", section="attendance_export"
        )
        permission.delete()
        chart_url = reverse("attendance_hours_chart")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(
            self.client.get(chart_url, {"program_id": self.program.pk}), self.url
        )
        permission.pk = None
        permission.organization = Organization.objects.create(
            name="Other permissions", subdomain="other-export-permissions"
        )
        permission.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_cross_organization_program_and_inconsistent_rows_are_excluded(self):
        foreign_org = Organization.objects.create(
            name="Other Attendance Org", subdomain="other-attendance"
        )
        foreign_program = Program.objects.create(
            organization=foreign_org,
            name="Foreign Program",
            active=True,
            start_date=self.program.start_date,
            end_date=self.program.end_date,
        )
        foreign_student = Student.objects.create(
            organization=foreign_org, legal_first_name="Foreign", last_name="Student"
        )
        foreign_program.features.add(*self.program.features.all())
        Enrollment.objects.create(
            organization=self.org,
            student=foreign_student,
            program=self.program,
            active=True,
        )
        self.session(foreign_student, self.timestamp(7, 9), self.timestamp(7, 10))
        AttendanceSession.objects.create(
            organization=foreign_org,
            program=self.program,
            student=self.student,
            check_in=self.timestamp(7, 9),
            check_out=self.timestamp(7, 10),
        )
        local_student = make_student(
            legal_first_name="Wrong Enrollment", last_name="Person"
        )
        enrollment = Enrollment.objects.create(
            student=local_student, program=self.program, active=True
        )
        Enrollment.objects.filter(pk=enrollment.pk).update(organization=foreign_org)
        self.session(local_student, self.timestamp(7, 9), self.timestamp(7, 10))
        foreign_url = reverse("attendance_program_export", args=[foreign_program.pk])

        foreign_response = self.client.get(foreign_url)
        self.assertRedirects(
            foreign_response, reverse("home"), fetch_redirect_response=False
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(list(csv.reader(StringIO(response.content.decode())))), 1)

    def test_only_active_enrollments_and_selected_program_are_exported(self):
        inactive = make_student(legal_first_name="Inactive", preferred_first_name="")
        graduated = make_student(
            legal_first_name="Graduated", preferred_first_name="", graduated=True
        )
        Enrollment.objects.create(student=inactive, program=self.program, active=False)
        Enrollment.objects.create(student=graduated, program=self.program, active=True)
        self.session(inactive, self.timestamp(7, 9), self.timestamp(7, 10))
        self.session(graduated, self.timestamp(7, 9), self.timestamp(7, 10))
        other_program = make_program(name="Other program")
        AttendanceSession.objects.create(
            organization=self.org,
            program=other_program,
            student=self.student,
            check_in=self.timestamp(7, 9),
            check_out=self.timestamp(7, 10),
        )

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(list(csv.reader(StringIO(response.content.decode())))), 1)

    def test_csv_escapes_formula_names_and_uses_elapsed_time_across_dst(self):
        self.student.preferred_first_name = "=First"
        self.student.last_name = "+Last"
        self.student.save(update_fields=["preferred_first_name", "last_name"])
        self.session(self.student, self.timestamp(8, 1, 30), self.timestamp(8, 3, 30))
        self.session(self.student, self.timestamp(6, 23), self.timestamp(7, 0))
        self.session(self.student, self.timestamp(10, 0), self.timestamp(10, 1))

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(StringIO(response.content.decode())))
        self.assertEqual(
            rows[1:],
            [["'=First", "'+Last", "2026-03-08 01:30", "2026-03-08 03:30", "60"]],
        )

    def test_export_requires_attendance_feature(self):
        self.program.features.clear()
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_export_requires_resolved_organization(self):
        request = RequestFactory().get(self.url)
        request.user = self.mentor
        request.organization = None
        with self.assertRaises(PermissionDenied):
            attendance_program_export_view(request, self.program.pk)

    def test_export_requires_both_program_dates(self):
        scoped_test_login(self.client, make_lead_mentor_user())
        for start, end in (
            (None, self.program.end_date),
            (self.program.start_date, None),
            (self.program.end_date, self.program.start_date),
            (self.program.start_date, date.max),
        ):
            with self.subTest(start=start, end=end):
                Program.objects.filter(pk=self.program.pk).update(
                    start_date=start, end_date=end
                )
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, "start and end dates", status_code=400)
                chart = self.client.get(
                    reverse("attendance_hours_chart"), {"program_id": self.program.pk}
                )
                self.assertNotContains(chart, self.url)
                self.assertContains(chart, "Set valid program start and end dates")

    def test_export_link_is_available_only_to_mentors_for_selected_program(self):
        chart_url = reverse("attendance_hours_chart")
        self.assertNotContains(self.client.get(chart_url), self.url)
        self.assertContains(
            self.client.get(chart_url, {"program_id": self.program.pk}), self.url
        )
        parent = make_parent_user()
        scoped_test_login(self.client, parent)
        self.assertNotContains(
            self.client.get(chart_url, {"program_id": self.program.pk}), self.url
        )


class AttendanceHoursChartViewTests(TestCase):
    """Tests for the mentor attendance hours chart page."""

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
        self.url = reverse("attendance_hours_chart")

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

        self.lead_user = make_lead_mentor_user()
        scoped_test_login(self.client, self.lead_user)
        self.program_url = f"{self.url}?program_id={self.program.pk}"

    def test_lead_mentor_can_access(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Attendance Hours Chart")

    def test_student_name_cannot_break_out_of_chart_script_data(self):
        malicious_name = '</script><script>alert("chart-xss")</script>'
        self.student1.preferred_first_name = malicious_name
        self.student1.save(update_fields=["preferred_first_name"])

        response = self.client.get(self.program_url)

        self.assertEqual(response.status_code, 200)
        self.assertIn(f"{malicious_name} Smith", response.context["chart_labels"])
        self.assertNotContains(response, '</script><script>alert("chart-xss")')
        self.assertContains(response, r"\u003C/script\u003E")

    def test_mentor_can_access(self):
        mentor = make_mentor_user()
        scoped_test_login(self.client, mentor)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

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
            student=self.student1, program=other_program, active=True
        )
        now = timezone.now()
        AttendanceSession.objects.create(
            program=other_program,
            student=self.student1,
            check_in=now - timedelta(days=5, hours=2),
            check_out=now - timedelta(days=5),
            duration_minutes=120,
        )
        url = f"{self.url}?program_id={other_program.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Spring Bot", content)

    def test_date_range_filter(self):
        now = timezone.now()
        old_check_in = now - timedelta(days=90, hours=3)
        old_check_out = old_check_in + timedelta(hours=2)
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student1,
            check_in=old_check_in,
            check_out=old_check_out,
            duration_minutes=120,
        )
        date_from = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        date_to = now.strftime("%Y-%m-%d")
        url = f"{self.url}?program_id={self.program.pk}&date_from={date_from}&date_to={date_to}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_chart_rendered(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("studentHoursChart", content)
        self.assertIn("var labels", content)
        self.assertIn("var data", content)

    def test_student_names_in_chart(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Alice Smith", content)
        self.assertIn("Bob Jones", content)

    def test_stats_displayed(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Students", content)
        self.assertIn("Avg Hours / Week", content)
        self.assertIn("Weeks Elapsed", content)
        self.assertIn("Exceeded Averages", content)

    def test_average_lines_in_chart(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("annotation", content)
        self.assertIn("3 hrs/wk", content)
        self.assertIn("6 hrs/wk", content)
        self.assertIn("9 hrs/wk", content)

    def test_custom_average_lines(self):
        from urllib.parse import quote

        avg_lines = quote(json.dumps([{"value": 2, "color": "#ff0000"}]))
        url = f"{self.program_url}&avg_lines={avg_lines}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("2 hrs/wk", content)

    def test_empty_program(self):
        empty_program = make_program(name="Empty Program", active=True)
        url = f"{self.url}?program_id={empty_program.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("No attendance data", content)

    def test_no_program_selected_shows_message(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Select a program", content)

    def test_attendance_disabled_program(self):
        no_att = Program.objects.create(
            name="No Attendance",
            active=True,
            start_date=timezone.now().date(),
            end_date=timezone.now().date() + timedelta(days=365),
        )
        url = f"{self.url}?program_id={no_att.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn("No Attendance", content.split('name="program_id"')[0])

    def test_student_list_table(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Alice Smith", content)
        self.assertIn("Bob Jones", content)
        self.assertIn("Sessions", content)

    def test_student_sorted_by_hours(self):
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
        response = self.client.get(self.program_url)
        content = response.content.decode()
        alice_pos = content.find("Alice Smith")
        bob_pos = content.find("Bob Jones")
        self.assertGreater(alice_pos, -1)
        self.assertGreater(bob_pos, -1)
        self.assertLess(alice_pos, bob_pos)

    def test_download_button_present(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("downloadChart", content)
        self.assertIn("Download PNG", content)

    def test_date_inputs_present(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn('name="date_from"', content)
        self.assertIn('name="date_to"', content)

    def test_program_dropdown_present(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn('name="program_id"', content)
        self.assertIn("Fall Bot", content)

    def test_annotation_plugin_loaded(self):
        response = self.client.get(self.url)
        content = response.content.decode()
        self.assertIn("chartjs-plugin-annotation", content)

    def test_view_hours_link(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn(reverse("student_hours", args=[self.student1.pk]), content)

    def test_default_dates_from_program(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        expected_start = self.program.start_date.isoformat()
        self.assertIn(f'value="{expected_start}"', content)
        expected_end = timezone.localtime().date().isoformat()
        self.assertIn(f'value="{expected_end}"', content)

    def test_default_dates_program_end_before_today(self):
        past_end = timezone.localtime().date() - timedelta(days=10)
        self.program.end_date = past_end
        self.program.save()
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn(f'value="{past_end.isoformat()}"', content)

    def test_explicit_dates_override_defaults(self):
        url = f"{self.program_url}&date_from=2025-01-01&date_to=2025-06-30"
        response = self.client.get(url)
        content = response.content.decode()
        self.assertIn('value="2025-01-01"', content)
        self.assertIn('value="2025-06-30"', content)

    def test_annotation_line_shows_total(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("hrs/wk =", content)

    def test_preferred_first_name_used(self):
        self.student1.preferred_first_name = "Alicia"
        self.student1.save()
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Alicia Smith", content)

    def test_fallback_to_legal_first_name(self):
        self.student1.preferred_first_name = ""
        self.student1.save()
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn(self.student1.legal_first_name + " Smith", content)

    def test_sort_alpha(self):
        url = f"{self.program_url}&sort=alpha"
        response = self.client.get(url)
        content = response.content.decode()
        alice_pos = content.find("Alice Smith")
        bob_pos = content.find("Bob Jones")
        self.assertGreater(alice_pos, -1)
        self.assertGreater(bob_pos, -1)
        self.assertLess(alice_pos, bob_pos)

    def test_sort_hours_default(self):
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
        response = self.client.get(self.program_url)
        content = response.content.decode()
        alice_pos = content.find("Alice Smith")
        bob_pos = content.find("Bob Jones")
        self.assertLess(alice_pos, bob_pos)

    def test_sort_toggle_buttons_present(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Sort by Hours", content)
        self.assertIn("A → Z", content)

    def test_weeks_elapsed_uses_date_from(self):
        date_from = (timezone.now().date() - timedelta(days=14)).isoformat()
        date_to = timezone.now().date().isoformat()
        url = (
            f"{self.url}?program_id={self.program.pk}"
            f"&date_from={date_from}&date_to={date_to}"
        )
        response = self.client.get(url)
        content = response.content.decode()
        self.assertIn("2", content)

    def test_exceeded_counts_displayed(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Exceeded Averages", content)
        self.assertIn("hrs/wk:", content)

    def test_include_unlogged_students_in_chart_and_list(self):
        # student3 is enrolled but has no attendance sessions
        student3 = make_student(preferred_first_name="Charlie", last_name="Brown")
        Enrollment.objects.create(student=student3, program=self.program, active=True)

        url = f"{self.program_url}&include_unlogged=1"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        # Charlie should be in context student_list with 0 hours
        student_list = response.context["student_list"]
        charlie_entry = next(
            (s for s in student_list if s["name"] == "Charlie Brown"), None
        )
        self.assertIsNotNone(charlie_entry)
        self.assertEqual(charlie_entry["total_hours"], 0.0)
        self.assertEqual(charlie_entry["session_count"], 0)
        self.assertIsNone(charlie_entry["last_attended"])
        self.assertEqual(charlie_entry["avg_per_week"], 0.0)

        # Charlie should be in chart labels with 0 in chart data
        chart_labels = response.context["chart_labels"]
        chart_data = response.context["chart_data"]
        self.assertIn("Charlie Brown", chart_labels)
        charlie_idx = chart_labels.index("Charlie Brown")
        self.assertEqual(chart_data[charlie_idx], 0.0)
        self.assertEqual(response.context["student_count"], 3)

        # Charlie should be in the rendered HTML
        content = response.content.decode()
        self.assertIn("Charlie Brown", content)

    def test_default_excludes_unlogged_students(self):
        student3 = make_student(preferred_first_name="Charlie", last_name="Brown")
        Enrollment.objects.create(student=student3, program=self.program, active=True)

        response = self.client.get(self.program_url)
        self.assertEqual(response.status_code, 200)

        chart_labels = response.context["chart_labels"]
        self.assertNotIn("Charlie Brown", chart_labels)
        student_list = response.context["student_list"]
        self.assertFalse(any(s["name"] == "Charlie Brown" for s in student_list))
        self.assertEqual(response.context["student_count"], 2)

    def test_include_unlogged_empty_program_shows_chart_and_table(self):
        empty_program = make_program(name="Zero Sessions Program", active=True)
        student = make_student(preferred_first_name="Dana", last_name="Scully")
        Enrollment.objects.create(student=student, program=empty_program, active=True)

        url = f"{self.url}?program_id={empty_program.pk}&include_unlogged=1"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.context["student_count"], 1)
        student_list = response.context["student_list"]
        self.assertEqual(student_list[0]["name"], "Dana Scully")
        self.assertEqual(student_list[0]["total_hours"], 0.0)

        content = response.content.decode()
        self.assertIn("Dana Scully", content)
        self.assertNotIn("No attendance data found", content)
        self.assertIn("studentHoursChart", content)

    def test_include_unlogged_ignores_inactive_and_graduated_students(self):
        # Inactive enrollment
        inactive_student = make_student(
            preferred_first_name="Inactive", last_name="User"
        )
        Enrollment.objects.create(
            student=inactive_student, program=self.program, active=False
        )

        # Graduated student
        grad_student = make_student(
            preferred_first_name="Graduated", last_name="Senior", graduated=True
        )
        Enrollment.objects.create(
            student=grad_student, program=self.program, active=True
        )

        url = f"{self.program_url}&include_unlogged=1"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        chart_labels = response.context["chart_labels"]
        self.assertNotIn("Inactive User", chart_labels)
        self.assertNotIn("Graduated Senior", chart_labels)

    def test_logged_sessions_exclude_inactive_and_graduated_students(self):
        # Inactive enrollment with logged sessions
        inactive_student = make_student(
            preferred_first_name="Former", last_name="Member"
        )
        Enrollment.objects.create(
            student=inactive_student, program=self.program, active=False
        )
        AttendanceSession.objects.create(
            student=inactive_student,
            program=self.program,
            check_in=timezone.now() - timedelta(days=2, hours=3),
            check_out=timezone.now() - timedelta(days=2),
            duration_minutes=180,
        )

        # Graduated student with logged sessions
        grad_student = make_student(
            preferred_first_name="Alum", last_name="Senior", graduated=True
        )
        Enrollment.objects.create(
            student=grad_student, program=self.program, active=True
        )
        AttendanceSession.objects.create(
            student=grad_student,
            program=self.program,
            check_in=timezone.now() - timedelta(days=3, hours=2),
            check_out=timezone.now() - timedelta(days=3),
            duration_minutes=120,
        )

        response = self.client.get(self.program_url)
        self.assertEqual(response.status_code, 200)

        chart_labels = response.context["chart_labels"]
        self.assertNotIn("Former Member", chart_labels)
        self.assertNotIn("Alum Senior", chart_labels)
        student_list = response.context["student_list"]
        self.assertFalse(any(s["name"] == "Former Member" for s in student_list))
        self.assertFalse(any(s["name"] == "Alum Senior" for s in student_list))

    def test_include_unlogged_sort_alpha_and_hours(self):
        student3 = make_student(preferred_first_name="Aaron", last_name="Adams")
        Enrollment.objects.create(student=student3, program=self.program, active=True)

        # Sort alpha: Aaron Adams should be first
        url_alpha = f"{self.program_url}&include_unlogged=1&sort=alpha"
        response = self.client.get(url_alpha)
        student_list = response.context["student_list"]
        chart_labels = response.context["chart_labels"]
        self.assertEqual(student_list[0]["name"], "Aaron Adams")
        self.assertEqual(chart_labels[0], "Aaron Adams")

        # Sort hours: Aaron Adams (0 hrs) should be last
        url_hours = f"{self.program_url}&include_unlogged=1&sort=hours"
        response = self.client.get(url_hours)
        student_list = response.context["student_list"]
        chart_labels = response.context["chart_labels"]
        self.assertEqual(student_list[-1]["name"], "Aaron Adams")
        self.assertEqual(chart_labels[-1], "Aaron Adams")

    def test_include_unlogged_preserved_in_sort_urls(self):
        url = f"{self.program_url}&include_unlogged=1"
        response = self.client.get(url)
        self.assertIn("include_unlogged=1", response.context["sort_hours_url"])
        self.assertIn("include_unlogged=1", response.context["sort_alpha_url"])

    def test_include_unlogged_checkbox_in_form(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn('name="include_unlogged"', content)
        self.assertNotIn('name="include_unlogged" value="1" checked', content)

        url = f"{self.program_url}&include_unlogged=1"
        response = self.client.get(url)
        content = response.content.decode()
        self.assertIn("checked", content)

    # ── Axis swap ──

    def test_swap_axis_button_present(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn("Swap Axis", content)
        self.assertIn("swapAxisBtn", content)
        self.assertIn("chartScrollWrap", content)

    def test_default_axis_is_horizontal(self):
        response = self.client.get(self.program_url)
        self.assertTrue(response.context["is_horizontal"])
        content = response.content.decode()
        self.assertIn("indexAxis: 'y'", content)
        self.assertNotIn("indexAxis: 'x'", content)
        self.assertIn("axis=vertical", content)

    def test_horizontal_axis_requested(self):
        response = self.client.get(f"{self.program_url}&axis=horizontal")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_horizontal"])
        content = response.content.decode()
        self.assertIn("indexAxis: 'y'", content)
        self.assertNotIn("indexAxis: 'x'", content)
        self.assertIn("axis=vertical", content)

    def test_invalid_axis_defaults_to_horizontal(self):
        response = self.client.get(f"{self.program_url}&axis=diagonal")
        self.assertTrue(response.context["is_horizontal"])
        content = response.content.decode()
        self.assertIn("indexAxis: 'y'", content)

    def test_swap_link_preserves_filters_and_switches_axis(self):
        url = (
            f"{self.url}?program_id={self.program.pk}"
            "&include_unlogged=1&sort=alpha&axis=horizontal"
        )
        response = self.client.get(url)
        swap_url = response.context["swap_axis_url"]
        self.assertIn("axis=vertical", swap_url)
        self.assertIn(f"program_id={self.program.pk}", swap_url)
        self.assertIn("include_unlogged=1", swap_url)
        self.assertIn("sort=alpha", swap_url)

    def test_horizontal_axis_preserved_in_sort_urls(self):
        response = self.client.get(f"{self.program_url}&axis=horizontal")
        self.assertIn("axis=horizontal", response.context["sort_hours_url"])
        self.assertIn("axis=horizontal", response.context["sort_alpha_url"])

    def test_days_column_counts_distinct_attended_days(self):
        """Multiple sessions on one day count as one attended day."""
        days_program = make_program(
            name="Days Bot",
            start_date=timezone.now().date() - timedelta(days=30),
        )
        student = make_student(preferred_first_name="Kate", last_name="Casey")
        Enrollment.objects.create(student=student, program=days_program, active=True)

        day1 = timezone.localdate()
        day2 = timezone.localdate() - timedelta(days=3)
        day1_midday = timezone.make_aware(
            datetime.combine(day1, datetime.min.time()).replace(
                hour=12, minute=0, second=0
            ),
            timezone.get_current_timezone(),
        )
        for offset, minutes in [(0, 60), (2, 90)]:
            check_in = day1_midday + timedelta(hours=offset)
            AttendanceSession.objects.create(
                program=days_program,
                student=student,
                check_in=check_in,
                check_out=check_in + timedelta(minutes=minutes),
                duration_minutes=minutes,
            )
        day2_midday = timezone.make_aware(
            datetime.combine(day2, datetime.min.time()).replace(
                hour=12, minute=0, second=0
            ),
            timezone.get_current_timezone(),
        )
        AttendanceSession.objects.create(
            program=days_program,
            student=student,
            check_in=day2_midday,
            check_out=day2_midday + timedelta(hours=1),
            duration_minutes=60,
        )

        url = f"{self.url}?program_id={days_program.pk}"
        response = self.client.get(url)
        student_list = response.context["student_list"]
        entry = next(s for s in student_list if s["name"] == "Kate Casey")
        self.assertEqual(entry["session_count"], 3)
        self.assertEqual(entry["days"], 2)

    def test_days_column_reflects_day_of_week_filter(self):
        """Days counts only the checked weekdays."""
        days_program = make_program(
            name="Days Bot",
            start_date=timezone.now().date() - timedelta(days=30),
        )
        student = make_student(preferred_first_name="Mona", last_name="Lise")
        Enrollment.objects.create(student=student, program=days_program, active=True)

        # Build sessions on the two most recent Mondays (Django week_day=2).
        # Anchor to the LOCAL date so the view's default date_to (local today)
        # never filters out "day 1" when UTC is already a day ahead.
        today = timezone.localdate()
        monday1 = today - timedelta(days=today.weekday())
        monday2 = monday1 - timedelta(days=7)
        for monday in (monday1, monday2):
            midday = timezone.make_aware(
                datetime.combine(monday, datetime.min.time()).replace(
                    hour=12, minute=0, second=0
                ),
                timezone.get_current_timezone(),
            )
            AttendanceSession.objects.create(
                program=days_program,
                student=student,
                check_in=midday,
                check_out=midday + timedelta(hours=1),
                duration_minutes=60,
            )

        url = f"{self.url}?program_id={days_program.pk}&days_of_week=2"
        response = self.client.get(url)
        student_list = response.context["student_list"]
        entry = next(s for s in student_list if s["name"] == "Mona Lise")
        self.assertEqual(entry["days"], 2)

        url = f"{self.url}?program_id={days_program.pk}&days_of_week=3"
        response = self.client.get(url)
        self.assertEqual(response.context["student_list"], [])

    def test_days_column_rendered_in_table(self):
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertIn(">Days<", content)

    def test_outreach_overlap_column_is_career_to_date_and_permission_gated(self):
        outreach_feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program.features.add(outreach_feature)
        event_date = timezone.localdate() - timedelta(days=1)
        event = create_outreach_event(
            program=self.program,
            organization=self.program.organization,
            name="Outreach Event",
            location_name="Loc O",
            location_address="Addr O",
            start_date=event_date,
            start_time=time(10),
            end_time=time(12),
        )
        check_in = timezone.make_aware(datetime.combine(event_date, time(10)))
        OutreachSignup.objects.create(
            organization=self.program.organization,
            student=self.student1,
            shift=event.shifts.first(),
            role=OutreachSignup.HELPER,
            checked_in_at=check_in,
            checked_out_at=check_in + timedelta(hours=2),
        )
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student1,
            organization=self.program.organization,
            check_in=check_in + timedelta(minutes=30),
            check_out=check_in + timedelta(minutes=90),
            duration_minutes=60,
        )
        # The assertion below runs the chart with a date window of "today"
        # (local), so student1 must have a *real* in-window session to appear
        # at all. Anchor it to the local calendar date (not "now - N hours") so
        # the student is reliably present at any time of day; this mirrors the
        # local-date anchoring used elsewhere in this file. The outreach
        # interval above is the previous day, so asserting a 1.0h overlap still
        # proves the column is career-to-date (not clipped by the date filter).
        today = timezone.localdate()
        today_start = timezone.make_aware(
            datetime.combine(today, time(12)),
            timezone.get_current_timezone(),
        )
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student1,
            organization=self.program.organization,
            check_in=today_start,
            check_out=today_start + timedelta(hours=1),
            duration_minutes=60,
        )

        filtered_response = self.client.get(
            f"{self.program_url}&date_from={timezone.localdate().isoformat()}"
        )
        entry = next(
            student
            for student in filtered_response.context["student_list"]
            if student["id"] == self.student1.pk
        )
        self.assertEqual(entry["overlap_hours"], 1.0)
        self.assertContains(filtered_response, "Outreach Overlap")
        self.assertContains(filtered_response, "career-to-date")

        mentor = make_mentor_user()
        RolePermission.objects.update_or_create(
            role="Mentor",
            section="outreach",
            defaults={"can_read": False, "can_write": False},
        )
        scoped_test_login(self.client, mentor)
        denied_response = self.client.get(self.program_url)
        self.assertEqual(denied_response.status_code, 200)
        self.assertFalse(denied_response.context["show_outreach_overlap"])
        self.assertNotContains(denied_response, "Outreach Overlap")

    def test_vertical_chart_adaptive_with_expand_button(self):
        """Wide (vertical-bar) layout fits the container by default and offers
        an expand icon that widens it so the wrapper scrolls."""
        url = f"{self.program_url}&axis=vertical"
        response = self.client.get(url)
        self.assertFalse(response.context["is_horizontal"])
        content = response.content.decode()
        # Default is adaptive: no forced per-student min-width inline.
        self.assertIn("indexAxis: 'x'", content)
        self.assertIn('id="expandChartBtn"', content)
        self.assertIn("data-chart-min-width", content)
        self.assertIn("chartScrollWrap", content)
        self.assertNotIn("min-width: ", content)

    def test_horizontal_chart_has_no_expand_button(self):
        """The default tall layout doesn't need the width-expand icon."""
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertNotIn('id="expandChartBtn"', content)

    def test_vertical_chart_rotates_name_labels_to_fit(self):
        """Names on the bottom axis rotate 90 degrees instead of ~15 so all
        students fit in less horizontal space."""
        url = f"{self.program_url}&axis=vertical"
        response = self.client.get(url)
        content = response.content.decode()
        self.assertIn("autoSkip: false", content)
        self.assertIn("maxRotation: 90", content)
        self.assertIn("minRotation: 90", content)

    def test_horizontal_chart_keeps_name_labels_flat(self):
        """The default tall layout leaves names on the left, unrotated."""
        response = self.client.get(self.program_url)
        content = response.content.decode()
        self.assertNotIn("maxRotation", content)
        self.assertNotIn("autoSkip", content)
        self.assertIn("overflow-x", content)
