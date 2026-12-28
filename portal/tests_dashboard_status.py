import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    Student,
)


class DashboardStatusTests(TestCase):
    """
    Permanent regression tests for dashboard program status grouping and collapsing.
    """

    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        # Setup Student
        self.student_user = User.objects.create_user(
            username="student",
            email="student@example.com",
        )
        self.student = Student.objects.create(
            organization=self.organization,
            user=self.student_user,
            preferred_first_name="Student",
            last_name="User",
        )

        # Setup Parent
        self.parent_user = User.objects.create_user(
            username="parent",
            email="parent@example.com",
        )
        self.parent = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="User",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent, student=self.student, relationship_to_student="parent"
        )

        today = datetime.date.today()

        # Active Program
        self.active_program = Program.objects.create(
            organization=self.organization,
            name="Active Program",
            active=True,
            start_date=today - datetime.timedelta(days=10),
            end_date=today + datetime.timedelta(days=10),
        )
        Enrollment.objects.create(student=self.student, program=self.active_program)

        # Upcoming Program
        self.upcoming_program = Program.objects.create(
            organization=self.organization,
            name="Upcoming Program",
            active=True,
            start_date=today + datetime.timedelta(days=10),
            end_date=today + datetime.timedelta(days=20),
        )
        Enrollment.objects.create(student=self.student, program=self.upcoming_program)

        # Inactive Program
        self.inactive_program = Program.objects.create(
            organization=self.organization,
            name="Inactive Program",
            active=False,
            start_date=today - datetime.timedelta(days=20),
            end_date=today - datetime.timedelta(days=10),
        )
        Enrollment.objects.create(student=self.student, program=self.inactive_program)

        # Withdrawn Program (Active program, but student is inactive)
        self.withdrawn_program = Program.objects.create(
            organization=self.organization,
            name="Withdrawn Program",
            active=True,
            start_date=today - datetime.timedelta(days=5),
            end_date=today + datetime.timedelta(days=5),
        )
        Enrollment.objects.create(
            student=self.student, program=self.withdrawn_program, active=False
        )

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_student_dashboard_groups_programs(self):
        self._login_as(self.student_user, "Student")
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)

        # Active program should be expanded (has "Dates:")
        self.assertContains(response, "Active Program")
        self.assertContains(response, "<strong>Dates:</strong>", count=1)

        # Others should be in accordion
        self.assertContains(response, "Upcoming Program")
        self.assertContains(response, "Inactive Program")
        self.assertContains(response, "Withdrawn Program")
        self.assertContains(response, "Withdrawn")
        self.assertContains(response, 'id="otherProgramsAccordion"')
        self.assertContains(response, "Past")
        self.assertContains(response, "Upcoming Programs")
        self.assertContains(response, "(3)")

    def test_parent_dashboard_groups_programs(self):
        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)

        # Active program should be expanded (has "Balance Owed:")
        self.assertContains(response, "Active Program")
        self.assertContains(response, "Balance Owed:", count=1)

        # Others should be in student-specific accordion
        self.assertContains(response, "Upcoming Program")
        self.assertContains(response, "Inactive Program")
        self.assertContains(response, "Withdrawn Program")
        self.assertContains(response, "Withdrawn")
        self.assertContains(response, f'id="otherProgramsAccordion{self.student.pk}"')
        self.assertContains(response, "Past")
        self.assertContains(response, "Upcoming Programs")
        self.assertContains(response, "(3)")

    def test_mentor_dashboard_shows_active_programs(self):
        # Setup Mentor
        mentor_user = User.objects.create_user(
            username="mentor",
            email="mentor@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )

        self._login_as(mentor_user, "Mentor")
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)

        # Should show Active Program
        self.assertContains(response, "Active Program")
        # Should also show Withdrawn Program because the program itself is ACTIVE
        self.assertContains(response, "Withdrawn Program")

        # Upcoming programs are visible too so mentors can prepare
        # (rosters/emails) before a program starts; inactive ones are not.
        self.assertContains(response, "Upcoming Program")
        self.assertNotContains(response, "Inactive Program")

        # Status badges distinguish current from upcoming programs
        # (Active Program + Withdrawn Program are current; one is upcoming).
        self.assertContains(response, ">Current</span>", count=2)
        self.assertContains(response, ">Upcoming</span>", count=1)

        # Should have links to details (both title link and button link)
        active_url = reverse("program_detail", args=[self.active_program.pk])
        upcoming_url = reverse("program_detail", args=[self.upcoming_program.pk])
        self.assertContains(response, active_url, count=2)
        self.assertContains(response, upcoming_url, count=2)
        self.assertContains(
            response,
            f'<a href="{active_url}" class="text-primary text-decoration-none">{self.active_program.name}</a>',
        )
        self.assertContains(
            response,
            f'<a href="{upcoming_url}" class="text-primary text-decoration-none">{self.upcoming_program.name}</a>',
        )
