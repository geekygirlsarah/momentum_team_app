import datetime
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Fee,
    Payment,
    Program,
    SlidingScale,
    Student,
)


class ParentPaymentsViewTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.organization,
            dict(org_account_enabled=True, org_email_domain="example.com"),
        )
        self.parent_user = User.objects.create_user(
            username="parent_user", email="parent@example.com"
        )
        self.parent = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="User",
            is_parent=True,
        )
        self.student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Student",
            last_name="One",
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent,
            student=self.student,
            relationship_to_student="parent",
        )

        self.mentor_user = User.objects.create_user(
            username="mentor_user", email="mentor@example.com"
        )
        Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )

        self.student_user = User.objects.create_user(
            username="student_user", email="student@example.com"
        )
        Student.objects.create(
            organization=self.organization,
            user=self.student_user,
            preferred_first_name="Student",
            last_name="User",
        )

        self.lead_mentor_user = User.objects.create_user(
            username="lead_mentor", email="lead@example.com"
        )
        lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor_user.groups.add(lead_mentor_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor_user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )

        self.program_a = Program.objects.create(
            name="Program A", active=True, organization=self.organization
        )
        self.program_b = Program.objects.create(
            name="Program B", active=True, organization=self.organization
        )
        Enrollment.objects.create(
            student=self.student, program=self.program_a, active=True
        )
        Enrollment.objects.create(
            student=self.student, program=self.program_b, active=True
        )

        Fee.objects.create(
            program=self.program_a,
            name="Program A Fee",
            amount=Decimal("100.00"),
            effective_date=datetime.date.today(),
        )
        Fee.objects.create(
            program=self.program_b,
            name="Program B Fee",
            amount=Decimal("50.00"),
            effective_date=datetime.date.today(),
        )
        Payment.objects.create(
            student=self.student,
            program=self.program_a,
            amount=Decimal("20.00"),
            paid_on=datetime.date.today(),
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

    def test_parent_sees_payments_nav_link(self):
        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("profile_dashboard"))
        self.assertContains(response, reverse("parent_payments"))
        self.assertContains(response, ">Payments<", html=False)

    def test_mentor_and_student_do_not_see_payments_nav_link(self):
        self._login_as(self.mentor_user, "Mentor")
        mentor_response = self.client.get(reverse("profile_dashboard"))
        self.assertNotContains(mentor_response, reverse("parent_payments"))

        self._login_as(self.student_user, "Student")
        student_response = self.client.get(reverse("profile_dashboard"))
        self.assertNotContains(student_response, reverse("parent_payments"))

    def test_parent_mentor_sees_payments_nav_link(self):
        """Adults flagged as both a parent and a mentor must still see Payments."""
        parent_mentor_user = User.objects.create_user(
            username="parent_mentor_user",
            email="parent-mentor@example.com",
        )
        parent_mentor = Adult.objects.create(
            organization=self.organization,
            user=parent_mentor_user,
            legal_first_name="Parent",
            last_name="Mentor",
            is_parent=True,
            is_mentor=True,
        )
        AdultStudentRelationship.objects.create(
            adult=parent_mentor,
            student=self.student,
            relationship_to_student="parent",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=parent_mentor_user,
            organization=self.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

        self._login_as(parent_mentor_user, "Parent")
        response = self.client.get(reverse("profile_dashboard"))
        self.assertContains(response, reverse("parent_payments"))
        self.assertContains(response, ">Payments<", html=False)

    def test_parent_mentor_can_access_payments_view(self):
        parent_mentor_user = User.objects.create_user(
            username="parent_mentor_user2",
            email="parent-mentor2@example.com",
        )
        parent_mentor = Adult.objects.create(
            organization=self.organization,
            user=parent_mentor_user,
            legal_first_name="Parent",
            last_name="Mentor",
            is_parent=True,
            is_mentor=True,
        )
        AdultStudentRelationship.objects.create(
            adult=parent_mentor,
            student=self.student,
            relationship_to_student="parent",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=parent_mentor_user,
            organization=self.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

        self._login_as(parent_mentor_user, "Parent")
        response = self.client.get(reverse("parent_payments"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")

    def test_parent_payments_summary_shows_students_then_programs_and_grand_total(self):
        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("parent_payments"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")
        self.assertContains(response, "Program A")
        self.assertContains(response, "Program B")
        self.assertContains(response, "View Balance")
        self.assertContains(
            response,
            reverse(
                "program_student_balance", args=[self.program_a.pk, self.student.pk]
            ),
        )
        self.assertEqual(response.context["grand_total"], Decimal("130.00"))
        self.assertContains(response, "Total Due: $130.00")
        self.assertContains(response, "Apply for Sliding Scale")
        self.assertEqual(len(response.context["student_rows"]), 1)
        self.assertEqual(len(response.context["student_rows"][0]["program_rows"]), 2)

    def test_parent_dashboard_family_total_due_banner(self):
        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("profile_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["family_total_owed"], Decimal("130.00"))
        self.assertContains(response, "Total Due:")
        self.assertContains(response, "$130.00")
        self.assertContains(response, "Pay Dues")
        self.assertContains(response, reverse("parent_payments"))

    def test_parent_payments_paid_in_full_state(self):
        Fee.objects.all().delete()
        Payment.objects.all().delete()

        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("parent_payments"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["grand_total"], Decimal("0.00"))
        self.assertContains(response, "Paid in Full")

    def test_parent_can_view_program_student_balance_sheet(self):
        self._login_as(self.parent_user, "Parent")
        response = self.client.get(
            reverse(
                "program_student_balance", args=[self.program_a.pk, self.student.pk]
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Balance Sheet")
        self.assertContains(response, "Program A Fee")
        self.assertContains(response, "Printable Version")

    def test_parent_payments_shows_withdraw_button_for_pending_sliding_scale(self):
        application = SlidingScale.objects.create(
            student=self.student,
            family_size=3,
            adjusted_gross_income=Decimal("25000.00"),
            status=SlidingScale.STATUS_PENDING,
            applied_by=self.parent,
        )

        self._login_as(self.parent_user, "Parent")
        response = self.client.get(reverse("parent_payments"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sliding Scale")
        self.assertContains(response, "Pending Review")
        self.assertContains(response, "Application pending review by a Lead Mentor.")
        withdraw_url = reverse("sliding_scale_withdraw", args=[application.pk])
        self.assertContains(response, withdraw_url)
        self.assertContains(response, "Withdraw Application")

    def test_students_mentors_and_lead_mentors_cannot_access_parent_payments_views(
        self,
    ):
        summary_url = reverse("parent_payments")

        self._login_as(self.student_user, "Student")
        self.assertEqual(self.client.get(summary_url).status_code, 302)

        self._login_as(self.mentor_user, "Mentor")
        self.assertEqual(self.client.get(summary_url).status_code, 302)

        self._login_as(self.lead_mentor_user, "LeadMentor")
        self.assertEqual(self.client.get(summary_url).status_code, 302)
