"""Inactive students (graduated, or enrolled in a program with an inactive
enrollment) must not be mixed in with active students. They should either be
excluded entirely (dropdowns/selection lists) or separated out (program-scoped
student list pages), matching the behavior of the program detail page.
"""

from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils.crypto import get_random_string

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import UserOrganizationMembership
from programs.forms import (
    AddExistingStudentToProgramForm,
    AdultForm,
    FeeAssignmentEditForm,
    PaymentForm,
    ProgramEmailBalancesForm,
    SlidingScaleForm,
)
from programs.models import Adult, Enrollment, Fee, FeeAssignment, Program, Student


class ActiveStudentDropdownTests(TestCase):
    """Inactive students must not appear in student dropdowns/selection lists."""

    def setUp(self):
        self.program = Program.objects.create(name="Season")
        organization_settings = dict(self.program.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.program.organization.settings = organization_settings
        self.program.organization.save(update_fields=["settings"])
        self.other_program = Program.objects.create(name="Past Season")
        self.active = Student.objects.create(legal_first_name="Active", last_name="A")
        Enrollment.objects.create(
            student=self.active, program=self.program, active=True
        )
        self.dropped = Student.objects.create(
            preferred_first_name="Dropped", last_name="B"
        )
        Enrollment.objects.create(
            student=self.dropped, program=self.program, active=False
        )
        self.graduated = Student.objects.create(
            preferred_first_name="Grad", last_name="C", graduated=True
        )
        Enrollment.objects.create(
            student=self.graduated, program=self.program, active=True
        )
        self.other_program_student = Student.objects.create(
            preferred_first_name="Other", last_name="D"
        )
        Enrollment.objects.create(
            student=self.other_program_student,
            program=self.other_program,
            active=True,
        )
        self.unenrolled = Student.objects.create(
            preferred_first_name="New", last_name="E"
        )
        self.graduated_unenrolled = Student.objects.create(
            preferred_first_name="Old Grad", last_name="F", graduated=True
        )

    def test_add_existing_student_form_excludes_graduated(self):
        form = AddExistingStudentToProgramForm(program=self.program)
        qs = form.fields["student"].queryset
        self.assertNotIn(self.active, qs)
        self.assertIn(self.unenrolled, qs)
        self.assertNotIn(self.graduated, qs)
        self.assertNotIn(self.graduated_unenrolled, qs)

    def test_adult_form_students_field_excludes_graduated(self):
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user = User.objects.create_user(username="admin")
        user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        form = AdultForm(user=user, organization=self.program.organization)
        qs = form.fields["students"].queryset
        self.assertIn(self.active, qs)
        self.assertNotIn(self.graduated, qs)

    def test_payment_form_only_lists_active_enrolled_students(self):
        form = PaymentForm(program=self.program)
        qs = list(form.fields["student"].queryset)
        self.assertIn(self.active, qs)
        self.assertNotIn(self.dropped, qs)
        self.assertNotIn(self.graduated, qs)
        self.assertNotIn(self.other_program_student, qs)
        self.assertNotIn(self.unenrolled, qs)

    def test_sliding_scale_form_with_program_only_lists_active_enrolled(self):
        form = SlidingScaleForm(
            program=self.program, organization=self.program.organization
        )
        qs = list(form.fields["student"].queryset)
        self.assertIn(self.active, qs)
        self.assertNotIn(self.dropped, qs)
        self.assertNotIn(self.graduated, qs)
        self.assertNotIn(self.other_program_student, qs)
        self.assertNotIn(self.unenrolled, qs)

    def test_sliding_scale_form_without_program_excludes_graduated(self):
        form = SlidingScaleForm(organization=self.program.organization)
        qs = list(form.fields["student"].queryset)
        self.assertIn(self.active, qs)
        self.assertIn(self.dropped, qs)
        self.assertIn(self.unenrolled, qs)
        self.assertNotIn(self.graduated, qs)

    def test_email_balances_form_only_lists_active_enrolled(self):
        form = ProgramEmailBalancesForm(
            program=self.program, organization=self.program.organization
        )
        qs = list(form.fields["student"].queryset)
        self.assertIn(self.active, qs)
        self.assertNotIn(self.dropped, qs)
        self.assertNotIn(self.graduated, qs)
        self.assertNotIn(self.other_program_student, qs)
        self.assertNotIn(self.unenrolled, qs)

    def test_balances_email_normalizes_message_and_inlines_styles(self):
        parent = Adult.objects.create(
            legal_first_name="Pat",
            last_name="Parent",
            personal_email="pat.balance@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        parent.students.add(self.active)
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user = User.objects.create_user(
            username="lead_bal",
            email="lead_bal@example.com",
        )
        user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=self.program.organization,
            login_email=user.email,
        )

        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due",
                "default_message": (
                    "<p>Dues coming</p>"
                    '<p style="mso-list:l0 level1 lfo1"><span style="mso-list:'
                    'Ignore">-<span>&nbsp;</span></span>Pay by Friday</p>'
                ),
                "recipient_filter": "all",
                "student": "",
                "test_email": "",
                "from_account": "DEFAULT",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["pat.balance@example.com"])
        html_part = sent.alternatives[0][0]
        self.assertIn("Program", html_part)  # rendered balance sheet
        self.assertIn("<ul><li>Pay by Friday</li></ul>", html_part)
        self.assertNotIn("mso-list", html_part)
        self.assertNotIn("mso-list", sent.body)
        self.assertIn("\u2022 Pay by Friday", sent.body)

    def test_balances_email_with_pasted_image_attaches_cid_image(self):
        parent = Adult.objects.create(
            legal_first_name="Pat",
            last_name="Parent",
            personal_email="pat.balance.img@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        parent.students.add(self.active)
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user = User.objects.create_user(
            username="lead_bal_img",
            email="lead_bal_img@example.com",
        )
        user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=self.program.organization,
            login_email=user.email,
        )

        png_data_url = (
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
            "hKmMIQAAAABJRU5ErkJggg=="
        )
        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due with chart",
                "default_message": f'<p>Please see invoice below:</p><img src="{png_data_url}" alt="Invoice receipt">',
                "recipient_filter": "all",
                "student": "",
                "test_email": "",
                "from_account": "DEFAULT",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        html_part = sent.alternatives[0][0]
        self.assertIn('src="cid:img_0@gos"', html_part)
        self.assertNotIn("data:image", html_part)
        self.assertEqual(len(sent.attachments), 1)
        self.assertEqual(sent.attachments[0]["Content-ID"], "<img_0@gos>")
        self.assertEqual(
            sent.attachments[0]["Content-Disposition"], 'inline; filename="img_0.jpg"'
        )

    def test_balances_email_excludes_inactive_and_graduated_students(self):
        """Balance emails must only be sent to parents of active students in the program."""
        # Active student parent
        active_parent = Adult.objects.create(
            legal_first_name="Active",
            last_name="Parent",
            personal_email="active.parent@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        active_parent.students.add(self.active)

        # Inactive enrollment student parent
        dropped_parent = Adult.objects.create(
            legal_first_name="Dropped",
            last_name="Parent",
            personal_email="dropped.parent@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        dropped_parent.students.add(self.dropped)

        # Graduated student parent
        grad_parent = Adult.objects.create(
            legal_first_name="Grad",
            last_name="Parent",
            personal_email="grad.parent@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        grad_parent.students.add(self.graduated)

        # Create a general program fee so every enrolled student has a balance
        Fee.objects.create(
            program=self.program, name="Program Fee", amount=Decimal("150.00")
        )

        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user = User.objects.create_user(
            username="lead_bal_filter",
            email="lead_bal_filter@example.com",
        )
        user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=self.program.organization,
            login_email=user.email,
        )

        # 1. recipient_filter = "all"
        mail.outbox = []
        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due - all",
                "default_message": "<p>Please pay dues.</p>",
                "recipient_filter": "all",
                "from_account": "DEFAULT",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["active.parent@example.com"])

        # 2. recipient_filter = "positive"
        mail.outbox = []
        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due - positive",
                "default_message": "<p>Please pay dues.</p>",
                "recipient_filter": "positive",
                "from_account": "DEFAULT",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["active.parent@example.com"])

        # 3. recipient_filter = "non_zero"
        mail.outbox = []
        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due - non_zero",
                "default_message": "<p>Please pay dues.</p>",
                "recipient_filter": "non_zero",
                "from_account": "DEFAULT",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["active.parent@example.com"])

        # 4. recipient_filter = "individual" targeting an inactive student
        mail.outbox = []
        response = self.client.post(
            reverse("program_dues_email", args=[self.program.pk]),
            {
                "program": self.program.pk,
                "subject": "Balance due - individual inactive",
                "default_message": "<p>Please pay dues.</p>",
                "recipient_filter": "individual",
                "student": self.dropped.pk,
                "from_account": "DEFAULT",
            },
        )
        # Should not send emails and show error or re-render
        self.assertEqual(len(mail.outbox), 0)

    def test_fee_assignment_form_only_lists_active_enrolled(self):
        fee = Fee.objects.create(program=self.program, name="Dues", amount="25.00")
        form = FeeAssignmentEditForm(program=self.program, fee=fee)
        qs = list(form.fields["students"].queryset)
        self.assertIn(self.active, qs)
        self.assertNotIn(self.dropped, qs)
        self.assertNotIn(self.graduated, qs)
        self.assertNotIn(self.other_program_student, qs)
        self.assertNotIn(self.unenrolled, qs)

    def test_fee_assignment_save_preserves_inactive_assignments(self):
        fee = Fee.objects.create(program=self.program, name="Dues", amount="25.00")
        FeeAssignment.objects.create(fee=fee, student=self.dropped)
        FeeAssignment.objects.create(fee=fee, student=self.graduated)
        form = FeeAssignmentEditForm(
            program=self.program,
            fee=fee,
            data={"students": [self.active.pk]},
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertTrue(
            FeeAssignment.objects.filter(fee=fee, student=self.active).exists()
        )
        self.assertTrue(
            FeeAssignment.objects.filter(fee=fee, student=self.dropped).exists()
        )
        self.assertTrue(
            FeeAssignment.objects.filter(fee=fee, student=self.graduated).exists()
        )


class ProgramStudentListSeparationTests(TestCase):
    """Program-scoped list pages must separate inactive students."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="leadmentor",
            email="leadmentor@example.com",
        )
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(self.lead_group)
        self.program = Program.objects.create(name="FLL 2025")
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        organization_settings = dict(self.program.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.program.organization.settings = organization_settings
        self.program.organization.save(update_fields=["settings"])
        scoped_login(
            self.client,
            self.user,
            organization=self.program.organization,
            login_email=self.user.email,
        )
        self.active = Student.objects.create(legal_first_name="Active", last_name="A")
        self.active_enrollment = Enrollment.objects.create(
            student=self.active, program=self.program, active=True
        )
        self.dropped = Student.objects.create(
            preferred_first_name="Dropped", last_name="B"
        )
        self.dropped_enrollment = Enrollment.objects.create(
            student=self.dropped, program=self.program, active=False
        )
        self.graduated = Student.objects.create(
            preferred_first_name="Grad", last_name="C", graduated=True
        )
        self.graduated_enrollment = Enrollment.objects.create(
            student=self.graduated, program=self.program, active=True
        )

    def test_assignment_page_separates_inactive_students(self):
        url = reverse("program_assignment", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        active_ids = {e.student_id for e in response.context["active_enrollments"]}
        inactive_ids = {e.student_id for e in response.context["inactive_enrollments"]}
        self.assertEqual(active_ids, {self.active.pk})
        self.assertEqual(inactive_ids, {self.dropped.pk, self.graduated.pk})

    def test_photo_grid_separates_inactive_students(self):
        url = reverse("program_student_photos", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        active_ids = {e.student_id for e in response.context["active_enrollments"]}
        inactive_ids = {e.student_id for e in response.context["inactive_enrollments"]}
        self.assertEqual(active_ids, {self.active.pk})
        self.assertEqual(inactive_ids, {self.dropped.pk, self.graduated.pk})


class InactiveStudentTest(TestCase):
    def setUp(self):
        self.program = Program.objects.create(
            name="Test Program",
            active=True,
            start_date="2026-01-01",
            end_date="2026-12-31",
        )
        self.admin_user = User.objects.create_user(
            username="admin",
            email="admin@example.com",
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.admin_user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=self.admin_user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        organization_settings = dict(self.program.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.program.organization.settings = organization_settings
        self.program.organization.save(update_fields=["settings"])
        scoped_login(
            self.client,
            self.admin_user,
            organization=self.program.organization,
            login_email=self.admin_user.email,
        )
        self.student = Student.objects.create(
            preferred_first_name="Active",
            last_name="Student",
            personal_email="active@example.com",
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )
        self.inactive_student = Student.objects.create(
            preferred_first_name="Inactive",
            last_name="Student",
            personal_email="inactive@example.com",
        )
        self.inactive_enrollment = Enrollment.objects.create(
            student=self.inactive_student, program=self.program, active=False
        )

    def test_program_detail_lists_inactive_enrollment_correctly(self):
        response = self.client.get(reverse("program_detail", args=[self.program.pk]))
        self.assertEqual(response.status_code, 200)
        active_enrollments = response.context["active_enrollments"]
        inactive_enrollments = response.context["inactive_enrollments"]
        self.assertIn(self.enrollment, active_enrollments)
        self.assertNotIn(self.inactive_enrollment, active_enrollments)
        self.assertIn(self.inactive_enrollment, inactive_enrollments)
        self.assertContains(response, "Students No Longer Active")
        self.assertContains(response, self.inactive_student.display_name)

    def test_program_detail_hides_inactive_students_from_mentor(self):
        mentor_user = User.objects.create_user(
            username="mentor_tester",
            email="mentor_tester@example.com",
        )
        Adult.objects.create(
            legal_first_name="Mentor",
            last_name="Tester",
            user=mentor_user,
            is_mentor=True,
            mentor_active=True,
            andrew_id="mentor_tester",
        )
        mentor_group, _ = Group.objects.get_or_create(name="Mentor")
        mentor_user.groups.add(mentor_group)
        UserOrganizationMembership.objects.update_or_create(
            user=mentor_user,
            organization=self.program.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

        scoped_login(
            self.client,
            mentor_user,
            organization=self.program.organization,
            login_email=mentor_user.email,
        )
        response = self.client.get(reverse("program_detail", args=[self.program.pk]))
        self.assertEqual(response.status_code, 200)
        active_enrollments = list(response.context["active_enrollments"])
        inactive_enrollments = list(response.context["inactive_enrollments"])
        self.assertIn(self.enrollment, active_enrollments)
        self.assertEqual(len(inactive_enrollments), 0)
        self.assertEqual(len(response.context["inactive_students"]), 0)
        self.assertEqual(response.context["inactive_enrollments_count"], 0)
        self.assertNotIn(self.inactive_student, response.context["enrolled_students"])
        self.assertNotContains(response, "Students No Longer Active")
        self.assertNotContains(response, self.inactive_student.display_name)

    def test_messaging_excludes_inactive_enrollments(self):
        from django.core import mail

        url = reverse("program_email", args=[self.program.pk])
        data = {
            "program": self.program.pk,
            "recipient_groups": ["students"],
            "subject": "Test Subject",
            "body": "Test Body",
            "from_account": "DEFAULT",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        all_recipients = []
        for m in mail.outbox:
            all_recipients.extend(m.to)
            all_recipients.extend(m.bcc)
        self.assertIn(self.student.personal_email, all_recipients)
        self.assertNotIn(self.inactive_student.personal_email, all_recipients)

    def test_enrollment_update_view_handles_active_flag(self):
        url = reverse("program_enrollment_update", args=[self.program.pk])
        data = {"enrollment_id": self.enrollment.id, "active": "false"}
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.active)


class InactiveStudentsDuesTest(TestCase):
    def setUp(self):
        password = get_random_string(32)
        self.program = Program.objects.create(name="Test Program")
        self.user = User.objects.create_user(
            username="admin", password=password, email="admin@example.com"
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        organization_settings = dict(self.program.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.program.organization.settings = organization_settings
        self.program.organization.save(update_fields=["settings"])
        scoped_login(
            self.client,
            self.user,
            organization=self.program.organization,
            login_email=self.user.email,
        )

    def test_inactive_students_separated(self):
        student_active = Student.objects.create(
            legal_first_name="Active", last_name="Student"
        )
        Enrollment.objects.create(
            student=student_active, program=self.program, active=True
        )
        student_inactive = Student.objects.create(
            legal_first_name="Inactive", last_name="Student"
        )
        Enrollment.objects.create(
            student=student_inactive, program=self.program, active=False
        )
        student_graduated = Student.objects.create(
            legal_first_name="Graduated", last_name="Student", graduated=True
        )
        Enrollment.objects.create(
            student=student_graduated, program=self.program, active=True
        )
        url = reverse("program_dues_owed", args=[self.program.pk])
        response = self.client.get(url)
        active_rows = response.context["active_rows"]
        self.assertEqual(len(active_rows), 1)
        self.assertEqual(active_rows[0]["student"], student_active)
        inactive_rows = response.context["inactive_rows"]
        self.assertEqual(len(inactive_rows), 2)
        self.assertEqual(inactive_rows[0]["student"], student_graduated)
        self.assertEqual(inactive_rows[1]["student"], student_inactive)
        self.assertEqual(len(active_rows) + len(inactive_rows), 3)
