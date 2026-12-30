import datetime
from decimal import Decimal

from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.models import Application
from GoSAdminPortal.tests.scoped_auth import scoped_login
from orders.models import OrderItem, Vendor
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


class Phase2DashboardViewTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.school = School.objects.create(
            name="Test High School", organization=self.organization
        )
        # Relative to today so the program stays "Active" whenever the suite
        # runs. Program.status compares against timezone.now(), and Mentors/
        # Students only see Active programs on their dashboards.
        today = timezone.localdate()
        self.program = Program.objects.create(
            organization=self.organization,
            name="Girls of Steel FRC 2026-2027",
            active=True,
            start_date=today - datetime.timedelta(days=30),
            end_date=today + datetime.timedelta(days=240),
        )
        self.lead_group, _ = AuthGroup.objects.get_or_create(name="LeadMentor")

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
            login_email=user.email or f"{user.username}@example.com",
        )

    def test_lead_mentor_dashboard_overview_and_quick_actions(self):
        lead_user = User.objects.create_user(
            username="lead_user",
            email="lead@example.com",
        )
        lead_user.groups.add(self.lead_group)
        UserOrganizationMembership.objects.create(
            user=lead_user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )

        # Create student and application
        student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Jane",
            last_name="Doe",
            school=self.school,
            date_of_birth=datetime.date(2009, 5, 1),
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)
        Application.objects.create(
            program=self.program,
            status=Application.Status.SUBMITTED,
            data={"step5-student": {"legal_first_name": "Applicant"}},
        )
        vendor = Vendor.objects.create(name="VEX Robotics")
        OrderItem.objects.create(
            item_name="Motor Controller",
            quantity=2,
            vendor=vendor,
            requested_by=lead_user,
            program=self.program,
        )

        self._login_as(lead_user, "LeadMentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Verify Lead Mentor Overview section
        self.assertContains(resp, "Lead Mentor Overview")
        self.assertContains(resp, "Active Programs")
        self.assertContains(resp, "Active Students")
        self.assertContains(resp, "Review Applications")
        self.assertContains(resp, "Order Requests")
        self.assertContains(resp, "Quick Actions:")
        self.assertContains(resp, reverse("application_review_list"))
        self.assertContains(resp, reverse("all_attendance"))
        self.assertContains(resp, reverse("portal_settings"))

    def test_multi_role_user_dashboard_role_filter_tabs(self):
        multi_user = User.objects.create_user(
            username="multi_user",
            email="multi@example.com",
        )
        multi_user.groups.add(self.lead_group)
        UserOrganizationMembership.objects.create(
            user=multi_user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )

        # Adult profile as Parent and Mentor
        adult = Adult.objects.create(
            organization=self.organization,
            user=multi_user,
            legal_first_name="Alex",
            last_name="MentorParent",
            is_parent=True,
            is_mentor=True,
            phone_number="412-555-1234",
        )
        for role in ("Mentor", "Parent"):
            UserOrganizationMembership.objects.get_or_create(
                user=multi_user,
                organization=self.organization,
                role=role,
                defaults={"is_active": True},
            )
        student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Sam",
            last_name="MentorParent",
            school=self.school,
            date_of_birth=datetime.date(2010, 1, 1),
        )
        AdultStudentRelationship.objects.create(
            adult=adult, student=student, relationship_to_student="mother"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)

        self._login_as(multi_user, "LeadMentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Multi-role filter bar is present
        self.assertContains(resp, 'id="dashboardRoleFilter"')
        self.assertContains(resp, "All Views")
        self.assertContains(resp, 'data-role-filter="lead-mentor"')
        self.assertContains(resp, 'data-role-filter="mentor"')
        self.assertContains(resp, 'data-role-filter="parent"')

        # Check section classes for JS role filtering
        self.assertContains(resp, "role-lead-mentor")
        self.assertContains(resp, "role-mentor")
        self.assertContains(resp, "role-parent")

        # CSP Compliance: verify script has nonce attribute
        self.assertRegex(resp.content.decode("utf-8"), r'<script nonce="[^"]+">')

    def test_student_dashboard_team_badges_and_quick_links(self):
        student_user = User.objects.create_user(
            username="student_features",
            email="student@example.com",
        )
        student = Student.objects.create(
            organization=self.organization,
            user=student_user,
            legal_first_name="Zoe",
            last_name="Robotics",
            school=self.school,
            graduation_year=2027,
        )
        team = Team.objects.create(
            team_type="FRC", number=3504, name="Girls of Steel", color="#198754"
        )
        mechanical_group = ProgramGroup.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Mechanical",
            color="#0d6efd",
        )
        alpha_crew_group = ProgramGroup.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Alpha Crew",
            color="#6c757d",
        )

        # Enable orders and outreach features
        feat_orders, _ = ProgramFeature.objects.get_or_create(
            key="orders", defaults={"name": "Orders"}
        )
        self.program.features.add(feat_orders)

        enrollment = Enrollment.objects.create(
            student=student,
            program=self.program,
            team=team,
            active=True,
        )
        enrollment.groups.add(mechanical_group, alpha_crew_group)

        self._login_as(student_user, "Student")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Student program card contains team, crew, subteam badges
        self.assertContains(resp, "FRC 3504")
        self.assertContains(resp, "Mechanical")
        self.assertContains(resp, "Alpha Crew")

        # Quick action links
        self.assertContains(resp, reverse("orders:order_list", args=[self.program.pk]))
        self.assertContains(
            resp, reverse("program_student_map", args=[self.program.pk])
        )
        self.assertContains(resp, reverse("program_detail", args=[self.program.pk]))

    def test_parent_dashboard_family_total_due_banner(self):
        parent_user = User.objects.create_user(
            username="parent_due",
            email="parent@example.com",
        )
        adult = Adult.objects.create(
            organization=self.organization,
            user=parent_user,
            legal_first_name="Pat",
            last_name="Parent",
            is_parent=True,
            phone_number="412-555-4321",
        )
        student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Chris",
            last_name="Parent",
            school=self.school,
            date_of_birth=datetime.date(2009, 8, 12),
        )
        AdultStudentRelationship.objects.create(
            adult=adult, student=student, relationship_to_student="father"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)

        # Create fee so balance is owed
        Fee.objects.create(
            program=self.program,
            name="Season Registration Fee",
            amount=Decimal("150.00"),
        )

        self._login_as(parent_user, "Parent")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Family Total Due banner with Pay Dues CTA
        self.assertContains(resp, "Total Due:")
        self.assertContains(resp, "$150.00")
        self.assertContains(resp, "Pay Dues")
        self.assertContains(resp, reverse("parent_payments"))

    def test_alumni_dashboard_rendering(self):
        alumni_user = User.objects.create_user(
            username="alumni_user",
            email="alumni@example.com",
        )
        student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Former",
            last_name="Student",
            school=self.school,
            graduation_year=2024,
            graduated=True,
        )
        adult = Adult.objects.create(
            organization=self.organization,
            user=alumni_user,
            legal_first_name="Former",
            last_name="Student",
            is_alumni=True,
            student_record=student,
            college="Carnegie Mellon University",
            field_of_study="Computer Science",
            employer="Robotics Institute",
        )
        Enrollment.objects.create(student=student, program=self.program, active=False)

        self._login_as(alumni_user, "Alumni")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Alumni Profile")
        self.assertContains(resp, "Carnegie Mellon University")
        self.assertContains(resp, "Computer Science")
        self.assertContains(resp, "Robotics Institute")
        self.assertContains(resp, "My Program History")
        self.assertContains(resp, self.program.name)

    def test_alumni_without_student_record_has_empty_enrollments(self):
        alumni_user = User.objects.create_user(
            username="alumni_without_student",
            email="alumni-no-student@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=alumni_user,
            legal_first_name="Former",
            last_name="Student",
            is_alumni=True,
        )

        self._login_as(alumni_user, "Alumni")
        response = self.client.get(reverse("profile_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["enrollments"], [])
        self.assertContains(response, "Alumni Profile")
        self.assertNotContains(response, "My Program History")

    def test_student_dashboard_role_badge(self):
        student_user = User.objects.create_user(
            username="student_dash",
            email="student-dash@example.com",
        )
        student = Student.objects.create(
            organization=self.organization,
            user=student_user,
            legal_first_name="Maya",
            last_name="Lin",
            school=self.school,
            graduation_year=2028,
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)

        self._login_as(student_user, "Student")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)

        # Welcome header has Student badge
        self.assertContains(resp, "Welcome, Maya!")
        self.assertContains(resp, "Student")
        self.assertContains(resp, "My Programs")
