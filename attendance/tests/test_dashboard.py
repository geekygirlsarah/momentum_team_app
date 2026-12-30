import datetime

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceSession
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import UserOrganizationMembership
from programs.models import Adult, Enrollment, Program, ProgramFeature, Student


class DashboardAttendanceTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="testuser", password="password"  # nosec B106
        )
        self.student = Student.objects.create(
            preferred_first_name="Test", last_name="Student", user=self.user
        )
        self.organization = self.student.organization
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True,
            org_email_domain="example.test",
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.organization,
            defaults={"role": "Student", "is_active": True},
        )
        self.program = Program.objects.create(
            name="Test Program",
            active=True,
            start_date=timezone.now().date() - datetime.timedelta(days=30),
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student, program=self.program
        )

        self.attendance_feature, _ = ProgramFeature.objects.get_or_create(
            key="attendance", defaults={"name": "Attendance"}
        )
        self.outreach_feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )

        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            host="testserver",
            login_email="testuser@example.test",
        )

    def test_dashboard_no_features(self):
        """If neither feature is enabled, show 'No ... hours are tracked'."""
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No attendance hours are tracked")
        self.assertContains(response, "No outreach hours are tracked")
        self.assertNotContains(response, "Hours logged this week")

    def test_dashboard_with_attendance_feature(self):
        """If attendance feature is enabled, show hours."""
        self.program.features.add(self.attendance_feature)

        # Create some attendance sessions
        now = timezone.now()
        # Week starts on Monday (matches attendance.services.get_attendance_stats)
        week_start = (now - datetime.timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        # Session from this week
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student,
            check_in=week_start + datetime.timedelta(hours=1),
            check_out=week_start + datetime.timedelta(hours=2),
            duration_minutes=60,
        )
        # Session from 2 weeks ago (before the current week)
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student,
            check_in=week_start - datetime.timedelta(days=14, hours=2),
            check_out=week_start - datetime.timedelta(days=14, hours=1),
            duration_minutes=60,
        )

        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "<strong>1.0</strong> hours logged this week", html=True
        )
        self.assertContains(
            response,
            "<strong>2.0</strong> hours logged since program started",
            html=True,
        )
        self.assertContains(response, "No outreach hours are tracked")

    def test_dashboard_parent_view(self):
        """Parent dashboard should also show student attendance."""
        parent_user = User.objects.create_user(
            username="parentuser", password="password"  # nosec B106
        )
        parent_adult = Adult.objects.create(
            user=parent_user,
            organization=self.organization,
            is_parent=True,
            legal_first_name="Parent",
        )
        parent_adult.students.add(self.student)
        UserOrganizationMembership.objects.get_or_create(
            user=parent_user,
            organization=self.organization,
            defaults={"role": "Parent", "is_active": True},
        )

        self.program.features.add(self.attendance_feature)

        # Create an attendance session
        now = timezone.now()
        # Week starts on Monday (matches attendance.services.get_attendance_stats)
        week_start = (now - datetime.timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        AttendanceSession.objects.create(
            program=self.program,
            student=self.student,
            check_in=week_start + datetime.timedelta(hours=1),
            check_out=week_start + datetime.timedelta(hours=2),
            duration_minutes=60,
        )

        scoped_login(
            self.client,
            parent_user,
            organization=self.organization,
            host="testserver",
            login_email="parentuser@example.test",
        )
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "<strong>1.0</strong> hours logged this week", html=True
        )
        self.assertContains(response, "No outreach hours are tracked")

    def test_dashboard_with_outreach_feature(self):
        """If outreach feature is enabled, 'No outreach hours are tracked' should disappear."""
        self.program.features.add(self.outreach_feature)

        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "No outreach hours are tracked")
        # Since we don't distinguish outreach hours yet, it shows the same stats card
        self.assertContains(
            response, "<strong>0.0</strong> hours logged this week", html=True
        )
