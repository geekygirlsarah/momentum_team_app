"""Email subsystem tests: balance emails, fee/payment/sliding scale notifications."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import get_organization_url, update_organization_settings
from programs.models import (
    Adult,
    Enrollment,
    Fee,
    Payment,
    Program,
    SlidingScale,
    Student,
)


class EmailBalancesTest(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.organization,
            dict(org_account_enabled=True, org_email_domain="example.com"),
        )
        self.user = User.objects.create_user(
            username="admin", email="admin@example.com"
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.client = Client()
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            login_email=self.user.email,
        )
        self.program = Program.objects.create(
            name="Test Program", active=True, organization=self.organization
        )
        self.s1 = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Alice",
            last_name="Alpha",
        )
        Enrollment.objects.create(student=self.s1, program=self.program)
        self.a1 = Adult.objects.create(
            organization=self.organization,
            preferred_first_name="P1",
            last_name="A1",
            personal_email="a1@example.com",
            email_updates=True,
        )
        self.s1.primary_contact = self.a1
        self.s1.save()

        self.s2 = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Bob",
            last_name="Beta",
        )
        Enrollment.objects.create(student=self.s2, program=self.program)
        self.a2 = Adult.objects.create(
            organization=self.organization,
            preferred_first_name="P2",
            last_name="A2",
            personal_email="a2@example.com",
            email_updates=True,
        )
        self.s2.primary_contact = self.a2
        self.s2.save()
        f1 = Fee.objects.create(
            program=self.program, name="Fee 1", amount=Decimal("100.00")
        )
        from programs.models import FeeAssignment

        FeeAssignment.objects.create(fee=f1, student=self.s2)

        self.s3 = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Charlie",
            last_name="Gamma",
        )
        Enrollment.objects.create(student=self.s3, program=self.program)
        self.a3 = Adult.objects.create(
            organization=self.organization,
            preferred_first_name="P3",
            last_name="A3",
            personal_email="a3@example.com",
            email_updates=True,
        )
        self.s3.primary_contact = self.a3
        self.s3.save()
        Payment.objects.create(
            student=self.s3,
            program=self.program,
            amount=Decimal("50.00"),
            paid_via="cash",
            paid_on=timezone.now().date(),
        )

    def test_view_get(self):
        url = reverse("program_dues_email", args=[self.program.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email Balance Sheets")

    def test_view_post_all(self):
        url = reverse("program_dues_email", args=[self.program.id])
        data = {
            "program": self.program.id,
            "subject": "Test Subject",
            "recipient_filter": "all",
            "from_account": "DEFAULT",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response, reverse("program_dues_owed", args=[self.program.id])
        )

    def test_view_post_positive(self):
        url = reverse("program_dues_email", args=[self.program.id])
        data = {
            "program": self.program.id,
            "subject": "Test Subject",
            "recipient_filter": "positive",
            "from_account": "DEFAULT",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)

    def test_view_post_individual(self):
        url = reverse("program_dues_email", args=[self.program.id])
        data = {
            "program": self.program.id,
            "subject": "Test Subject",
            "recipient_filter": "individual",
            "student": self.s1.id,
            "from_account": "DEFAULT",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)

    def test_student_dropdown_labels_with_balances(self):
        url = reverse("program_dues_email", args=[self.program.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alice Alpha ($0.00)")
        self.assertContains(response, "Bob Beta ($100.00)")
        self.assertContains(response, "Charlie Gamma ($-50.00)")

    def test_tenant_statement_calculation_matches_existing_local_balances(self):
        from programs.utils.balances import (
            TenantBalanceStatementCalculator,
            get_student_balance_data,
        )

        SlidingScale.objects.create(
            organization=self.program.organization,
            student=self.s2,
            status=SlidingScale.STATUS_APPROVED,
            percent=Decimal("25.00"),
            date=timezone.localdate(),
        )
        students = [self.s1, self.s2, self.s3]
        calculator = TenantBalanceStatementCalculator(
            self.program.organization, students, [self.program]
        )

        for student in students:
            with self.subTest(student=student.pk):
                self.assertEqual(
                    calculator.get_balance_data(student, self.program),
                    get_student_balance_data(student, self.program),
                )

    def test_balance_choice_labels_do_not_query_per_student(self):
        from programs.forms import ProgramEmailBalancesForm

        form = ProgramEmailBalancesForm(
            program=self.program, organization=self.program.organization
        )
        with self.assertNumQueries(1):
            labels = [label for _, label in form.fields["student"].choices]

        self.assertIn("Bob Beta ($100.00)", labels)

    def test_tenant_statement_calculation_matches_historical_fee_windows(self):
        from programs.models import FeeAssignment
        from programs.utils.balances import (
            TenantBalanceStatementCalculator,
            get_student_balance_data,
        )

        organization = self.program.organization
        today = timezone.localdate()
        program = Program.objects.create(
            organization=organization,
            name="Historical balance program",
            start_date=today - timedelta(days=100),
            end_date=today + timedelta(days=10),
        )
        for student in (self.s1, self.s2):
            Enrollment.objects.create(
                organization=organization, student=student, program=program
            )
        Fee.objects.create(
            organization=organization,
            program=program,
            name="Early fee",
            amount=Decimal("50.50"),
            effective_date=today - timedelta(days=90),
        )
        assigned_fee = Fee.objects.create(
            organization=organization,
            program=program,
            name="Assigned fee",
            amount=Decimal("125.25"),
            effective_date=today - timedelta(days=40),
        )
        FeeAssignment.objects.create(
            organization=organization, fee=assigned_fee, student=self.s1
        )
        Fee.objects.create(
            organization=organization,
            program=program,
            name="Recent fee",
            amount=Decimal("30.00"),
            effective_date=today - timedelta(days=5),
        )
        for start, end, percent in ((60, 10, "33.33"), (30, -5, "20.00")):
            SlidingScale.objects.create(
                organization=organization,
                student=self.s2,
                status=SlidingScale.STATUS_APPROVED,
                percent=Decimal(percent),
                date=today - timedelta(days=start),
                expiration_date=today - timedelta(days=end),
            )
        Payment.objects.create(
            organization=organization,
            student=self.s2,
            program=program,
            amount=Decimal("12.50"),
            paid_on=today - timedelta(days=2),
            paid_via="check",
            check_number=17,
        )

        calculator = TenantBalanceStatementCalculator(
            organization, [self.s1, self.s2], [self.program, program]
        )
        for student in (self.s1, self.s2):
            for selected_program in (self.program, program):
                for can_view_sliding in (True, False):
                    with self.subTest(
                        student=student.pk,
                        program=selected_program.pk,
                        can_view_sliding=can_view_sliding,
                    ):
                        self.assertEqual(
                            calculator.get_balance_data(
                                student, selected_program, can_view_sliding
                            ),
                            get_student_balance_data(
                                student, selected_program, can_view_sliding
                            ),
                        )


@override_settings(FILE_ENCRYPTION_KEY="ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg=")
class AutoEmailNotificationsTest(TestCase):
    def setUp(self):
        self.program = Program.objects.create(name="Test Program", active=True)
        self.lead_user = User.objects.create_user(
            username="test-lead-mentor",
            email="lead-mentor@example.com",
            password="password",
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=self.lead_user,
            organization=self.program.organization,
            role="LeadMentor",
            is_active=True,
        )
        Adult.objects.create(
            organization=self.program.organization,
            user=self.lead_user,
            legal_first_name="Lead",
            last_name="Mentor",
            personal_email="lead-contact@example.com",
        )
        self.student = Student.objects.create(
            preferred_first_name="Alice", last_name="Alpha"
        )
        self.parent = Adult.objects.create(
            legal_first_name="Parent",
            last_name="Alpha",
            personal_email="parent@example.com",
            email_updates=True,
            is_parent=True,
        )
        self.student.primary_contact = self.parent
        self.student.save()
        Enrollment.objects.create(student=self.student, program=self.program)

    def test_fee_added_sends_email(self):
        mail.outbox = []
        Fee.objects.create(
            program=self.program, name="Registration Fee", amount=Decimal("50.00")
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])
        self.assertIn("Registration Fee", mail.outbox[0].subject)
        self.assertIn("50.00", mail.outbox[0].body)
        self.assertEqual(len(mail.outbox[0].alternatives), 1)
        html_content, mimetype = mail.outbox[0].alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn("A new fee has been added", html_content)
        self.assertIn("$50.00", html_content)
        parent_payments_url = (
            f"{get_organization_url(self.program.organization)}"
            f"{reverse('parent_payments')}"
        )
        self.assertIn(f'href="{parent_payments_url}"', html_content)

    def test_payment_added_sends_email(self):
        Fee.objects.create(
            program=self.program, name="Registration Fee", amount=Decimal("100.00")
        )
        mail.outbox = []
        Payment.objects.create(
            student=self.student,
            program=self.program,
            amount=Decimal("40.00"),
            paid_on=timezone.now().date(),
            paid_via="cash",
            notes="Initial payment",
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])
        self.assertIn("Payment Recorded", mail.outbox[0].subject)
        self.assertIn("40.00", mail.outbox[0].body)
        self.assertIn("Initial payment", mail.outbox[0].body)
        self.assertIn("60.00", mail.outbox[0].body)
        self.assertEqual(len(mail.outbox[0].alternatives), 1)
        html_content, mimetype = mail.outbox[0].alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn("$40.00", html_content)
        self.assertIn("Initial payment", html_content)
        self.assertIn("$60.00", html_content)
        parent_payments_url = (
            f"{get_organization_url(self.program.organization)}"
            f"{reverse('parent_payments')}"
        )
        self.assertIn(f'href="{parent_payments_url}"', html_content)

    def test_payment_notification_does_not_disclose_foreign_fee(self):
        from organizations.models import Organization

        foreign_org = Organization.objects.create(
            name="Payment Fee Beta",
            subdomain="payment-fee-beta",
        )
        Fee.objects.create(
            organization=foreign_org,
            program=self.program,
            name="Beta Secret Fee",
            amount=Decimal("999.00"),
        )
        mail.outbox = []

        Payment.objects.create(
            organization=self.program.organization,
            student=self.student,
            program=self.program,
            amount=Decimal("40.00"),
            paid_on=timezone.now().date(),
            paid_via="cash",
        )

        contents = "\n".join(
            message.body + "\n" + "\n".join(part[0] for part in message.alternatives)
            for message in mail.outbox
        )
        self.assertNotIn("Beta Secret Fee", contents)
        self.assertNotIn("999.00", contents)

    def test_foreign_fee_does_not_trigger_local_fee_notification(self):
        from organizations.models import Organization

        foreign_org = Organization.objects.create(
            name="New Fee Beta",
            subdomain="new-fee-beta",
        )
        mail.outbox = []

        Fee.objects.create(
            organization=foreign_org,
            program=self.program,
            name="Beta Secret Fee",
            amount=Decimal("999.00"),
        )

        contents = "\n".join(
            message.subject
            + "\n"
            + message.body
            + "\n"
            + "\n".join(part[0] for part in message.alternatives)
            for message in mail.outbox
        )
        self.assertNotIn("Beta Secret Fee", contents)
        self.assertNotIn("999.00", contents)

    def test_sliding_scale_approved_directly_sends_email(self):
        mail.outbox = []
        SlidingScale.objects.create(
            student=self.student,
            percent=Decimal("50.00"),
            status=SlidingScale.STATUS_APPROVED,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])
        self.assertIn("Sliding Scale Application Approved", mail.outbox[0].subject)
        self.assertIn("50.00%", mail.outbox[0].body)
        self.assertEqual(len(mail.outbox[0].alternatives), 1)
        html_content, mimetype = mail.outbox[0].alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn("50.00%", html_content)

    def test_sliding_scale_application_submitted_notifies_parent_and_lead_mentor(self):
        mail.outbox = []
        SlidingScale.objects.create(
            student=self.student,
            family_size=4,
            adjusted_gross_income=Decimal("30000.00"),
            status=SlidingScale.STATUS_PENDING,
        )
        self.assertEqual(len(mail.outbox), 2)
        subjects = [m.subject for m in mail.outbox]
        self.assertTrue(
            any("Sliding Scale Application Submitted" in s for s in subjects)
        )
        self.assertTrue(
            any("New Sliding Scale Application to Review" in s for s in subjects)
        )
        reviewer_email = next(
            message
            for message in mail.outbox
            if "Sliding Scale Application to Review" in message.subject
        )
        self.assertEqual(reviewer_email.to, ["lead-contact@example.com"])
        self.assertEqual(
            reviewer_email.subject, "New Sliding Scale Application to Review"
        )
        reviewer_content = (
            reviewer_email.body + "\n" + reviewer_email.alternatives[0][0]
        )
        self.assertNotIn("Alice Alpha", reviewer_content)
        self.assertNotIn("30000.00", reviewer_content)
        self.assertNotIn("Household Size", reviewer_content)

    def test_sliding_scale_declined_notifies_parent_and_deletes_documents(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from programs.models import TaxForm

        application = SlidingScale.objects.create(
            student=self.student,
            family_size=2,
            adjusted_gross_income=Decimal("60000.00"),
            status=SlidingScale.STATUS_PENDING,
        )
        TaxForm.objects.create(
            sliding_scale=application, file=SimpleUploadedFile("t.pdf", b"content")
        )
        self.assertEqual(application.tax_forms.count(), 1)
        mail.outbox = []
        application.status = SlidingScale.STATUS_DECLINED
        application.decline_reason = "Income exceeds the sliding scale threshold."
        application.save()
        self.assertEqual(application.tax_forms.count(), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Sliding Scale Application Update", mail.outbox[0].subject)
        self.assertIn(
            "Income exceeds the sliding scale threshold.", mail.outbox[0].body
        )

    def test_no_email_if_email_updates_false(self):
        self.parent.email_updates = False
        self.parent.save()
        mail.outbox = []
        Fee.objects.create(
            program=self.program, name="Another Fee", amount=Decimal("10.00")
        )
        self.assertEqual(len(mail.outbox), 0)

    def test_sliding_scale_submitted_email_includes_expiration_and_programs(self):
        from datetime import date

        mail.outbox = []
        exp_date = date(2025, 12, 31)
        SlidingScale.objects.create(
            student=self.student,
            family_size=4,
            adjusted_gross_income=Decimal("30000.00"),
            expiration_date=exp_date,
            status=SlidingScale.STATUS_PENDING,
        )
        self.assertEqual(len(mail.outbox), 2)
        # Find the parent email (not the lead mentor email)
        parent_emails = [
            m for m in mail.outbox if "Sliding Scale Application Submitted" in m.subject
        ]
        self.assertEqual(len(parent_emails), 1)
        email = parent_emails[0]
        self.assertEqual(email.to, [self.parent.personal_email])
        html_content, _ = email.alternatives[0]
        self.assertIn("Valid Through:", html_content)
        self.assertIn("Dec. 31, 2025", html_content)
        self.assertIn("Test Program", html_content)

        reviewer_email = next(
            m for m in mail.outbox if "Application to Review" in m.subject
        )
        self.assertEqual(reviewer_email.to, ["lead-contact@example.com"])
        self.assertNotIn("Alice Alpha", reviewer_email.body)
        self.assertNotIn("30000.00", reviewer_email.body)

    def test_sliding_scale_approved_email_includes_programs(self):
        mail.outbox = []
        SlidingScale.objects.create(
            student=self.student,
            percent=Decimal("50.00"),
            status=SlidingScale.STATUS_APPROVED,
        )
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, [self.parent.personal_email])
        html_content, _ = email.alternatives[0]
        self.assertIn("Programs currently covered:", html_content)
        self.assertIn("Test Program", html_content)

    def test_notification_emails_have_reply_to_and_sender_identity(self):
        from programs.utils.notifications import (
            get_sender_connection,
            send_otp_email,
            send_templated_notification,
        )

        with override_settings(
            NOTIFICATION_FROM_EMAIL="notifications@girlsofsteelrobotics.org",
            DEFAULT_FROM_NAME="Girls of Steel Notifications",
            DEFAULT_REPLY_TO_EMAIL="leads@girlsofsteelrobotics.org",
        ):
            mail.outbox = []
            send_otp_email("user@example.com", "123456")
            self.assertEqual(len(mail.outbox), 1)
            otp_msg = mail.outbox[0]
            self.assertEqual(otp_msg.to, ["user@example.com"])
            self.assertEqual(otp_msg.reply_to, ["leads@girlsofsteelrobotics.org"])
            self.assertIn("notifications@girlsofsteelrobotics.org", otp_msg.from_email)

            mail.outbox = []
            fee = Fee.objects.create(name="F", amount=10, program=self.program)
            mail.outbox = []
            send_templated_notification(
                "Test Notice",
                "programs/emails/fee_added.html",
                {
                    "student": self.student,
                    "fee": fee,
                    "program": self.program,
                    "balance": 10,
                },
                ["recipient@example.com"],
            )
            self.assertEqual(len(mail.outbox), 1)
            notice_msg = mail.outbox[0]
            self.assertEqual(notice_msg.to, ["recipient@example.com"])
            self.assertEqual(notice_msg.reply_to, ["leads@girlsofsteelrobotics.org"])

    def test_get_sender_connection_resolves_sender_and_reply_to(self):
        from programs.utils.notifications import get_sender_connection

        with override_settings(
            NOTIFICATION_FROM_EMAIL="notifications@girlsofsteelrobotics.org",
            DEFAULT_REPLY_TO_EMAIL="leads@girlsofsteelrobotics.org",
        ):
            # Default connection
            conn, from_email, reply_to = get_sender_connection("DEFAULT")
            self.assertIn("notifications@girlsofsteelrobotics.org", from_email)
            self.assertEqual(reply_to, "leads@girlsofsteelrobotics.org")

        # Configured account
        with override_settings(
            EMAIL_SENDER_ACCOUNTS=[
                {
                    "key": "fll",
                    "display_name": "Girls of Steel FLL",
                    "email": "fll@girlsofsteelrobotics.org",
                    "reply_to": "fll-leads@girlsofsteelrobotics.org",
                }
            ]
        ):
            conn, from_email, reply_to = get_sender_connection("fll")
            self.assertEqual(
                from_email, '"Girls of Steel FLL" <fll@girlsofsteelrobotics.org>'
            )
            self.assertEqual(reply_to, "fll-leads@girlsofsteelrobotics.org")
