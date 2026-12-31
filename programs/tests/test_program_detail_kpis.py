import datetime
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from attendance.models import StudentPresence
from momentum.tests.scoped_auth import scoped_login
from orders.models import OrderItem
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
)
from programs.models import Group as ProgramGroup
from programs.models import (
    Program,
    ProgramFeature,
    Student,
    Team,
)


@override_settings(FILE_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=")
class ProgramDetailKPITests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.organization,
            dict(org_account_enabled=True, org_email_domain="example.com"),
        )
        password = "password123"  # nosec B105
        # Lead Mentor
        self.lead_user = User.objects.create_user(
            username="lead_user", password=password, email="lead@example.com"
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user.groups.add(lm_group)

        # Regular Mentor
        self.mentor_user = User.objects.create_user(
            username="mentor_user", password=password, email="mentor@example.com"
        )
        self.mentor_adult = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="Person",
            is_mentor=True,
        )

        # Parent & Student
        self.parent_user = User.objects.create_user(
            username="parent_user", password=password, email="parent@example.com"
        )
        self.parent_adult = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="Guardian",
            is_parent=True,
        )
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Jane",
            last_name="Doe",
            date_of_birth=datetime.date(2008, 5, 10),
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.parent_adult,
            student=self.student,
            relationship_to_student="parent",
        )

        # Program with features. The date window is relative to today so the
        # program stays "Active" whenever the suite runs: Program.status
        # compares start_date/end_date against timezone.now(), and Mentors only
        # get read access to Active/Upcoming programs.
        today = timezone.localdate()
        self.program = Program.objects.create(
            organization=self.organization,
            name="Robotics Flagship",
            active=True,
            start_date=today - datetime.timedelta(days=180),
            end_date=today + datetime.timedelta(days=180),
        )
        UserOrganizationMembership.objects.create(
            user=self.lead_user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.f_bg, _ = ProgramFeature.objects.get_or_create(
            key="background-checks", defaults={"name": "Background Checks"}
        )
        self.f_orders, _ = ProgramFeature.objects.get_or_create(
            key="orders", defaults={"name": "Order Requests"}
        )
        self.f_signout, _ = ProgramFeature.objects.get_or_create(
            key="signout-sheet", defaults={"name": "Sign-out Sheet"}
        )
        self.program.features.add(self.f_bg, self.f_orders, self.f_signout)

        self.team = Team.objects.create(
            team_type="FRC",
            number=3504,
            name="Girls of Steel",
            color="#e91e63",
        )
        self.enrollment = Enrollment.objects.create(
            organization=self.organization,
            student=self.student,
            program=self.program,
            active=True,
            team=self.team,
        )
        self.url = reverse("program_detail", args=[self.program.pk])

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        if role in ("LeadMentor", "Mentor"):
            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_program_detail_renders_kpi_cards_and_action_dropdowns(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Manage Roster")
        self.assertContains(response, "Views")
        self.assertContains(response, "Finances")
        self.assertEqual(response.context["active_enrollments_count"], 1)
        self.assertContains(response, "Active Students")
        self.assertContains(response, "Jane Doe")
        self.assertContains(response, "FRC 3504")

    def test_program_detail_shows_bg_check_needed_until_required_checks_are_cleared(
        self,
    ):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BG Check Needed")

        active_types = BackgroundCheckType.objects.filter(
            is_active=True, applies_to_students=True
        )
        for check_type in active_types:
            BackgroundCheck.objects.create(
                student=self.student,
                check_type=check_type,
                cleared=True,
                obtained_date=datetime.date.today() - datetime.timedelta(days=365),
            )

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "BG Check Needed")

    def test_health_warning_callout_rendered_when_medical_info_exists(self):
        # Set allergies on student
        self.student.allergies = "Peanut allergy"
        self.student.save()

        # Both Lead Mentor and Regular Mentor should see the health callout
        for username in ("lead_user", "mentor_user"):
            user = getattr(self, username)
            self._login_as(user, "LeadMentor" if user is self.lead_user else "Mentor")
            resp = self.client.get(self.url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Health &amp; Dietary Notes on File")
            self.assertContains(resp, "1 enrolled student")
            self.assertContains(
                resp, reverse("program_medical_info", args=[self.program.pk])
            )

    def test_health_warning_callout_hidden_when_no_medical_info(self):
        self.student.allergies = ""
        self.student.dietary_restrictions = ""
        self.student.medical_notes = ""
        self.student.save()

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Health &amp; Dietary Notes on File")

    def test_priority_1_pending_orders_card_takes_precedence(self):
        # Create unassigned pending order item for this program
        OrderItem.objects.create(
            program=self.program,
            item_name="Aluminium Tube 1x1",
            quantity=Decimal("2"),
            unit_price=Decimal("15.50"),
            requested_by=self.lead_user,
        )
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Pending Order Requests")
        self.assertContains(resp, "1 Item Pending")
        self.assertContains(resp, "$31.00")
        # Roster assignment card should not be shown because Orders has higher priority.
        self.assertNotContains(resp, "Roster Assignments")

    def test_priority_2_team_assignments_card_when_no_pending_orders(self):
        # No pending orders exist, but a team exists.
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Roster Assignments")
        self.assertContains(resp, "1 / 1 Assigned")
        self.assertNotContains(resp, "Pending Order Requests")

    def test_priority_3_attendance_card_when_no_orders_and_no_teams(self):
        # Remove team assignments and all teams/groups.
        self.enrollment.team = None
        self.enrollment.save()
        Team.objects.all().delete()
        ProgramGroup.objects.all().delete()

        # Mark presence today
        StudentPresence.objects.create(
            program=self.program,
            student=self.student,
            date=timezone.localdate(),
            status=StudentPresence.PRESENT,
        )

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Today's Attendance")
        self.assertContains(resp, "1 Present Today")
        self.assertNotContains(resp, "Roster Assignments")
        self.assertNotContains(resp, "Pending Order Requests")

    def test_priority_4_program_status_card_when_no_orders_teams_or_attendance(self):
        # Clear teams and remove attendance features
        self.enrollment.team = None
        self.enrollment.save()
        Team.objects.all().delete()
        self.program.features.clear()

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Program Status")
        self.assertContains(resp, "Active")

    def test_lead_mentor_sees_clearance_card_and_dynamic_card(self):
        # Lead mentor should see Clearances / Safety card
        self._login_as(self.lead_user, "LeadMentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "Clearances / Safety")
        # And also the dynamic card (Roster Assignments)
        self.assertContains(resp, "Roster Assignments")

    def test_mentor_does_not_see_clearance_card(self):
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertNotContains(resp, "Clearances / Safety")

    def test_active_students_card_displays_group_counts_and_breakdown(self):
        mechanical = ProgramGroup.objects.create(
            organization=self.program.organization,
            name="Mechanical",
            program=self.program,
            color="#2196f3",
        )
        chassis = ProgramGroup.objects.create(
            organization=self.program.organization,
            name="Chassis Project",
            program=self.program,
            color="#4caf50",
        )

        self.enrollment.groups.add(mechanical, chassis)

        # Add second student in FTC team
        student2 = Student.objects.create(
            legal_first_name="Alice",
            last_name="Smith",
            date_of_birth=datetime.date(2009, 3, 15),
        )
        team2 = Team.objects.create(
            team_type="FTC",
            number=9820,
            name="Girls of Steel FTC",
            color="#9c27b0",
        )
        second_enrollment = Enrollment.objects.create(
            student=student2,
            program=self.program,
            active=True,
            team=team2,
        )
        second_enrollment.groups.add(mechanical)

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        # Active students title and main count
        self.assertContains(resp, "Active Students")
        self.assertContains(resp, "2 students")

        # Subtitle shows the unique assigned teams and groups.
        self.assertContains(resp, "2 teams &middot; 2 groups")

        # Group breakdown pills
        self.assertContains(resp, "FRC 3504: 1")
        self.assertContains(resp, "FTC 9820: 1")
        self.assertContains(resp, "Mechanical: 2")
        self.assertContains(resp, "Chassis Project: 1")

    def test_active_students_card_with_zero_groups_assigned(self):
        self.enrollment.team = None
        self.enrollment.save()

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        self.assertContains(resp, "1 student")
        self.assertContains(resp, "0 teams &middot; 0 groups")

    def test_lead_mentor_sees_export_options_modal(self):
        self._login_as(self.lead_user, "LeadMentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="exportStudentsModal"')
        self.assertContains(
            resp,
            f'action="{reverse("program_student_export", args=[self.program.pk])}"',
        )
        self.assertContains(resp, 'name="columns" value="student_email"')
        self.assertContains(resp, 'name="columns" value="parent1_email"')
        self.assertContains(resp, 'name="columns" value="total_fees"')
        self.assertContains(
            resp,
            'name="columns" value="student_email" id="exportColumnStudentEmail" checked',
        )
        self.assertContains(
            resp,
            'name="columns" value="parent1_email" id="exportColumnParent1Email" checked',
        )
        self.assertContains(
            resp, 'name="columns" value="total_fees" id="exportColumnTotalFees" checked'
        )
        self.assertNotContains(resp, 'name="groups"')

    def test_mentor_gets_plain_export_link(self):
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'id="exportStudentsModal"')
        self.assertContains(
            resp, reverse("program_student_export", args=[self.program.pk])
        )
