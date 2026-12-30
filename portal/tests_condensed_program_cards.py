import datetime
from decimal import Decimal

from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Fee,
)
from programs.models import Group as ProgramGroup
from programs.models import (
    Program,
    ProgramFeature,
    School,
    Student,
    Team,
)


class CondensedProgramCardsTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.school = School.objects.create(
            name="Central High", organization=self.organization
        )
        self.lead_group, _ = AuthGroup.objects.get_or_create(name="LeadMentor")
        self.mentor_group, _ = AuthGroup.objects.get_or_create(name="Mentor")

        # Dates are relative to today so "Active"/"Upcoming" hold whenever the
        # suite runs. Program.status compares against timezone.now(), and
        # Mentors can only read programs that are Active or Upcoming.
        today = timezone.localdate()
        self.program = Program.objects.create(
            organization=self.organization,
            name="Girls of Steel FRC 2026-2027",
            active=True,
            description="A very long program description that should not clutter the condensed dashboard program card view.",
            start_date=today - datetime.timedelta(days=30),
            end_date=today + datetime.timedelta(days=240),
        )
        self.upcoming_program = Program.objects.create(
            organization=self.organization,
            name="Girls of Steel FTC 2026-2027",
            active=True,
            description="Another detailed description for the upcoming FTC robotics competition program.",
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=240),
        )

        self.feat_att, _ = ProgramFeature.objects.get_or_create(
            key="attendance", defaults={"name": "Attendance"}
        )
        self.feat_outreach, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.feat_orders, _ = ProgramFeature.objects.get_or_create(
            key="orders", defaults={"name": "Orders"}
        )

        self.program.features.add(self.feat_att, self.feat_outreach, self.feat_orders)

    def _login_as(self, user, role):
        if not user.email:
            user.email = f"{user.username}@example.com"
            user.save(update_fields=["email"])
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

    def test_mentor_dashboard_program_cards_no_descriptions(self):
        mentor_user = User.objects.create_user(
            username="mentor_condensed",
            email="mentor@example.com",
        )
        mentor_user.groups.add(self.mentor_group)
        Adult.objects.create(
            organization=self.organization,
            user=mentor_user,
            legal_first_name="Mentor",
            last_name="Test",
            is_mentor=True,
            mentor_active=True,
        )

        self._login_as(mentor_user, "Mentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Program titles and dates should be present
        self.assertContains(resp, "Girls of Steel FRC 2026-2027")
        self.assertContains(resp, "Girls of Steel FTC 2026-2027")
        self.assertContains(resp, "2026")
        self.assertContains(resp, "2027")

        # Long descriptions must NOT be in the cards
        self.assertNotContains(resp, "A very long program description")
        self.assertNotContains(resp, "Another detailed description")

        # View details action links
        self.assertContains(resp, reverse("program_detail", args=[self.program.pk]))
        self.assertContains(
            resp, reverse("program_detail", args=[self.upcoming_program.pk])
        )

    def test_student_dashboard_program_card_condensed_and_modern(self):
        student_user = User.objects.create_user(username="student_condensed")
        student = Student.objects.create(
            organization=self.organization,
            user=student_user,
            legal_first_name="Sasha",
            last_name="Student",
            school=self.school,
            graduation_year=2028,
        )
        team = Team.objects.create(
            team_type="FRC", number=3504, name="Girls of Steel", color="#0d6efd"
        )
        software_group = ProgramGroup.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Software",
            color="#198754",
        )
        beta_crew_group = ProgramGroup.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Beta Crew",
            color="#6c757d",
        )

        enrollment = Enrollment.objects.create(
            student=student,
            program=self.program,
            team=team,
            active=True,
        )
        enrollment.groups.add(software_group, beta_crew_group)

        self._login_as(student_user, "Student")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Program title and group badges
        self.assertContains(resp, "Girls of Steel FRC 2026-2027")
        self.assertContains(resp, "FRC 3504")
        self.assertContains(resp, "Software")
        self.assertContains(resp, "Beta Crew")

        # Dates & CTAs
        self.assertContains(resp, "Dates:")
        self.assertContains(resp, reverse("orders:order_list", args=[self.program.pk]))
        self.assertContains(
            resp, reverse("program_student_map", args=[self.program.pk])
        )
        self.assertContains(resp, reverse("program_detail", args=[self.program.pk]))

    def test_parent_dashboard_program_card_condensed(self):
        parent_user = User.objects.create_user(
            username="parent_condensed",
            email="parent@example.com",
        )
        adult = Adult.objects.create(
            organization=self.organization,
            user=parent_user,
            legal_first_name="Morgan",
            last_name="Parent",
            is_parent=True,
        )
        student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Taylor",
            last_name="Parent",
            school=self.school,
            graduation_year=2029,
        )
        AdultStudentRelationship.objects.create(
            adult=adult, student=student, relationship_to_student="guardian"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)

        Fee.objects.create(
            program=self.program,
            name="Registration",
            amount=Decimal("100.00"),
        )

        self._login_as(parent_user, "Parent")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Student card & program row
        self.assertContains(resp, "Taylor Parent")
        self.assertContains(resp, "Girls of Steel FRC 2026-2027")
        self.assertContains(resp, "Balance Owed:")
        self.assertContains(resp, "$100.00")
        self.assertContains(
            resp, reverse("program_student_map", args=[self.program.pk])
        )
