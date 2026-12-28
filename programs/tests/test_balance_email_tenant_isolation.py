from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth.models import Group, User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core import mail
from django.http import Http404
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationEmailDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from programs.models import (
    Adult,
    AdultStudentRelationship,
    EmailHistory,
    EmailHistoryAddress,
    Enrollment,
    Fee,
    FeeAssignment,
    Payment,
    Program,
    SlidingScale,
    Student,
)
from programs.utils.notifications import get_sender_connection
from programs.views.finances import ProgramEmailBalancesView


@override_settings(
    MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}},
    EMAIL_SENDER_ACCOUNTS=[
        {"key": "platform-named", "email": "platform-named@example.test"}
    ],
    DEFAULT_FROM_EMAIL="platform@example.test",
    NOTIFICATION_FROM_EMAIL=None,
    TESTING=True,
)
class BalanceEmailTenantIsolationTests(TestCase):
    def setUp(self):
        self.gos = Organization.objects.get(slug="gos")
        self.alpha = Organization.objects.create(
            name="Balance Alpha", slug="balance-alpha", subdomain="balance-alpha"
        )
        self.beta = Organization.objects.create(
            name="Balance Beta", slug="balance-beta", subdomain="balance-beta"
        )
        self.host = "balance-alpha.localhost"
        self.beta_host = "balance-beta.localhost"
        self.user = User.objects.create_user(
            username="balance-lead", email="balance-lead@example.test"
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        operator = User.objects.create_superuser(
            username="balance-operator", email="operator@example.test"
        )
        self.sending_domain = OrganizationEmailDomain.objects.create(
            organization=self.alpha,
            hostname="example.test",
            status=OrganizationEmailDomain.STATUS_APPROVED,
            approved_by=operator,
            approved_at=timezone.now(),
        )
        for org in (self.gos, self.alpha, self.beta):
            UserOrganizationMembership.objects.create(
                organization=org, user=self.user, role="LeadMentor", is_active=True
            )
        alpha_settings = dict(self.alpha.settings or {})
        alpha_settings.update(org_account_enabled=True, org_email_domain="example.test")
        self.alpha.settings = alpha_settings
        self.alpha.save(update_fields=["settings"])
        scoped_login(
            self.client,
            self.user,
            organization=self.alpha,
            host=self.host,
            login_email="balance-lead@example.test",
        )

        for org, key, brand in (
            (self.gos, "gos-sender", "GoS Secret Brand"),
            (self.alpha, "alpha-sender", "Alpha Statement Brand"),
            (self.beta, "beta-sender", "Beta Statement Brand"),
        ):
            OrganizationSettings.objects.update_or_create(
                organization=org,
                defaults={
                    "data": {
                        "email_settings": {
                            "organization_name": brand,
                            "notification_from_email": f"{key}-default@example.test",
                            "reply_to_email": f"{key}-reply@example.test",
                            "sender_accounts": [
                                {
                                    "key": key,
                                    "email": f"{key}@example.test",
                                    "display_name": key,
                                }
                            ],
                        }
                    }
                },
            )

        self.program = Program.objects.create(
            organization=self.alpha, name="Alpha Program", active=True
        )
        self.foreign_program = Program.objects.create(
            organization=self.beta, name="Beta Secret Program", active=True
        )
        self.student = self.make_student(self.alpha, "Alpha")
        self.foreign_student = self.make_student(self.beta, "BetaSecret")
        Enrollment.objects.create(
            organization=self.alpha, program=self.program, student=self.student
        )
        Enrollment.objects.create(
            organization=self.beta,
            program=self.foreign_program,
            student=self.foreign_student,
        )
        self.fee = Fee.objects.create(
            organization=self.alpha,
            program=self.program,
            name="Local tuition",
            amount=Decimal("125.00"),
        )
        self.parent = self.make_parent(self.alpha, "alpha-parent@example.test")
        self.foreign_parent = self.make_parent(self.beta, "beta-parent@example.test")
        AdultStudentRelationship.objects.create(
            organization=self.alpha, student=self.student, adult=self.parent
        )
        AdultStudentRelationship.objects.create(
            organization=self.beta,
            student=self.foreign_student,
            adult=self.foreign_parent,
        )
        mail.outbox = []

    def make_student(self, organization, name):
        return Student.objects.create(
            organization=organization, legal_first_name=name, last_name="Student"
        )

    def make_parent(self, organization, email):
        return Adult.objects.create(
            organization=organization,
            legal_first_name="Guardian",
            last_name="Contact",
            personal_email=email,
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )

    def url(self, program=None):
        return reverse("program_dues_email", args=[(program or self.program).pk])

    def post_statement(self, program=None, host=None, **extra):
        program = program or self.program
        email_settings = OrganizationSettings.objects.get(
            organization=program.organization
        ).data.get("email_settings", {})
        accounts = email_settings.get("sender_accounts") or []
        data = {
            "program": extra.pop("hidden_program", str(program.pk)),
            "subject": "Balance statement",
            "recipient_filter": "all",
            "from_account": accounts[0]["key"] if accounts else "DEFAULT",
            **extra,
        }
        return self.client.post(self.url(program), data, HTTP_HOST=host or self.host)

    def test_local_balance_label_is_preserved(self):
        response = self.client.get(self.url(), HTTP_HOST=self.host)
        self.assertContains(response, "Alpha Student ($125.00)")

    def test_foreign_program_url_does_not_disclose_or_send(self):
        with self.subTest(method="GET"):
            response = self.client.get(
                self.url(self.foreign_program), HTTP_HOST=self.host
            )
            self.assertNotIn(b"Beta Secret Program", response.content)
            self.assertNotIn(b"BetaSecret Student", response.content)
        with self.subTest(method="POST"):
            self.post_statement(self.foreign_program)
            self.assertEqual(mail.outbox, [])

    def test_hidden_program_must_match_url(self):
        other_local = Program.objects.create(
            organization=self.alpha, name="Other Alpha Program"
        )
        for program in (self.foreign_program, other_local):
            with self.subTest(program=program.name):
                mail.outbox = []
                self.post_statement(hidden_program=str(program.pk))
                self.assertEqual(mail.outbox, [])

    def test_sender_choices_are_only_current_organization(self):
        beta_user = User.objects.create_user(
            username="balance-beta-lead", email="balance-beta-lead@example.test"
        )
        UserOrganizationMembership.objects.create(
            organization=self.beta,
            user=beta_user,
            role="LeadMentor",
            is_active=True,
        )
        beta_settings = dict(self.beta.settings or {})
        beta_settings.update(org_account_enabled=True, org_email_domain="example.test")
        self.beta.settings = beta_settings
        self.beta.save(update_fields=["settings"])
        beta_client = Client()
        scoped_login(
            beta_client,
            beta_user,
            organization=self.beta,
            host=self.beta_host,
            login_email="balance-beta-lead@example.test",
        )
        for host, url, expected in (
            (self.host, self.url(), "alpha-sender"),
            (self.beta_host, self.url(self.foreign_program), "beta-sender"),
        ):
            with self.subTest(host=host):
                client = self.client if host == self.host else beta_client
                response = client.get(url, HTTP_HOST=host)
                choices = dict(response.context["form"].fields["from_account"].choices)
                self.assertEqual(set(choices), {"", expected})

    def test_unconfigured_tenant_does_not_offer_platform_named_sender(self):
        OrganizationSettings.objects.filter(organization=self.alpha).update(
            data={"email_settings": {}}
        )
        response = self.client.get(self.url(), HTTP_HOST=self.host)
        choices = dict(response.context["form"].fields["from_account"].choices)
        self.assertEqual(set(choices), {"DEFAULT"})

    def test_confirmation_identifies_the_current_organization(self):
        response = self.client.get(self.url(), HTTP_HOST=self.host)

        self.assertContains(
            response, "This message is written on behalf of Balance Alpha."
        )
        self.assertNotContains(
            response, "This message is written on behalf of Girls of Steel Robotics."
        )

    def test_invalid_recipient_warning_does_not_identify_student(self):
        self.parent.personal_email = " "
        self.parent.org_email = ""
        self.parent.save(update_fields=["personal_email", "org_email"])

        with self.assertLogs("programs.email", level="WARNING") as captured:
            self.post_statement()

        self.assertNotIn(self.student.display_name, " ".join(captured.output))
        self.assertEqual(mail.outbox, [])

    def test_dispatch_failure_log_omits_exception_details(self):
        with (
            patch(
                "programs.views.finances.send_messages_in_background",
                side_effect=ValueError("alpha-parent@example.test balance $125"),
            ),
            self.assertLogs("programs.email", level="ERROR") as captured,
        ):
            self.post_statement()

        logs = " ".join(captured.output)
        self.assertIn("ValueError", logs)
        self.assertNotIn("alpha-parent@example.test", logs)
        self.assertNotIn("$125", logs)

    def test_unconfigured_preview_uses_momentum_branding(self):
        OrganizationSettings.objects.filter(organization=self.alpha).update(data={})
        mail.outbox = []

        self.post_statement(test_email="preview@example.test")

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        self.assertIn("Momentum", html)
        self.assertIn("Momentum", message.from_email)
        self.assertIn("platform@example.test", message.from_email)
        for forbidden in (
            "Girls of Steel",
            "Carnegie Mellon",
            "Elizabeth Kysel",
            "Sarah Withee",
            "girlsofsteelrobotics.org",
        ):
            self.assertNotIn(forbidden, html)

    def test_explicit_balance_branding_is_preserved(self):
        org_settings = OrganizationSettings.objects.get(organization=self.alpha)
        org_settings.data["email_settings"]["sender_accounts"] = []
        org_settings.data["email_settings"].update(
            address_line1="Alpha Address",
            contact_name="Alpha Contact",
            footer_text="Alpha Footer",
        )
        org_settings.save(update_fields=["data"])
        mail.outbox = []

        self.post_statement(test_email="preview@example.test")

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Alpha Statement Brand", mail.outbox[0].from_email)
        html = mail.outbox[0].alternatives[0][0]
        for value in (
            "Alpha Statement Brand",
            "Alpha Address",
            "Alpha Contact",
            "Alpha Footer",
        ):
            self.assertIn(value, html)

    def test_foreign_sender_submission_is_rejected(self):
        for sender in (
            "beta-sender",
            "gos-sender",
            "platform-named",
            "DEFAULT",
            "MOMENTUM",
            "",
        ):
            with self.subTest(sender=sender):
                mail.outbox = []
                self.post_statement(from_account=sender)
                self.assertEqual(mail.outbox, [])

    def test_enabled_momentum_sender_uses_platform_address_not_override(self):
        config = OrganizationSettings.objects.get(organization=self.alpha)
        config.data["email_settings"]["allow_momentum_sender"] = True
        config.save(update_fields=["data"])

        self.post_statement(from_account="MOMENTUM", test_email="preview@example.test")

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("platform@example.test", mail.outbox[0].from_email)
        self.assertEqual(mail.outbox[0].reply_to, ["alpha-sender-reply@example.test"])

    def test_removed_sender_does_not_send_balance_statement(self):
        config = OrganizationSettings.objects.get(organization=self.alpha)

        def remove_sender(*args, **kwargs):
            config.data["email_settings"]["sender_accounts"] = []
            config.save(update_fields=["data"])
            return get_sender_connection(*args, **kwargs)

        with patch(
            "programs.views.finances.get_sender_connection", side_effect=remove_sender
        ):
            response = self.post_statement(test_email="preview@example.test")
        self.assertEqual(response.status_code, 200)
        self.assertIn("from_account", response.context["form"].errors)
        self.assertEqual(mail.outbox, [])

    def test_disabled_sending_domain_does_not_send_balance_statement(self):
        self.sending_domain.status = OrganizationEmailDomain.STATUS_DISABLED
        self.sending_domain.save(update_fields=["status"])

        response = self.post_statement(test_email="preview@example.test")

        self.assertIn("from_account", response.context["form"].errors)
        self.assertEqual(mail.outbox, [])

    def test_foreign_student_and_mismatched_enrollments_are_not_selectable(self):
        bad_local = self.make_student(self.alpha, "BadEnrollment")
        Enrollment.objects.create(
            organization=self.beta, program=self.program, student=bad_local
        )
        Enrollment.objects.create(
            organization=self.alpha, program=self.program, student=self.foreign_student
        )
        response = self.client.get(self.url(), HTTP_HOST=self.host)
        choices = set(
            response.context["form"]
            .fields["student"]
            .queryset.values_list("pk", flat=True)
        )
        self.assertEqual(choices, {self.student.pk})

    def test_foreign_student_and_mismatched_enrollment_posts_do_not_send(self):
        bad_local = self.make_student(self.alpha, "BadEnrollment")
        Enrollment.objects.create(
            organization=self.beta, program=self.program, student=bad_local
        )
        Enrollment.objects.create(
            organization=self.alpha, program=self.program, student=self.foreign_student
        )
        bad_parent = self.make_parent(self.alpha, "bad-enrollment@example.test")
        AdultStudentRelationship.objects.create(
            organization=self.alpha, student=bad_local, adult=bad_parent
        )
        mail.outbox = []
        for student in (bad_local, self.foreign_student):
            with self.subTest(student=student.legal_first_name):
                mail.outbox = []
                self.post_statement(
                    recipient_filter="individual", student=str(student.pk)
                )
                self.assertEqual(mail.outbox, [])

    def assert_message_is_local(self, message, recipients, sender):
        self.assertEqual(message.to, recipients)
        self.assertIn(sender, message.from_email)
        html = message.alternatives[0][0]
        self.assertIn("Alpha Statement Brand", html)
        self.assertIn("Alpha Student", html)
        self.assertIn("125.00", html)
        self.assertNotIn("Beta Statement Brand", html)
        self.assertNotIn("GoS Secret Brand", html)
        self.assertNotIn("BetaSecret Student", html)
        self.assertEqual(len(message.bcc), 0)

    def test_actual_statement_uses_local_recipient_brand_sender_and_no_bcc(self):
        org_settings = OrganizationSettings.objects.get(organization=self.alpha)
        org_settings.data["email_settings"]["sender_accounts"] = []
        org_settings.save(update_fields=["data"])
        self.post_statement()
        self.assertEqual(len(mail.outbox), 1)
        self.assert_message_is_local(
            mail.outbox[0],
            [self.parent.personal_email],
            "alpha-sender-default@example.test",
        )

    @override_settings(FILE_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_past_due_statement_is_saved_in_email_history(self):
        self.fee.due_date = timezone.localdate() - timedelta(days=1)
        self.fee.save(update_fields=["due_date"])
        second_parent = self.make_parent(self.alpha, "second-parent@example.test")
        AdultStudentRelationship.objects.create(
            organization=self.alpha, student=self.student, adult=second_parent
        )
        mail.outbox = []

        self.post_statement(
            recipient_filter="past_due", default_message="Please review."
        )

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        history = EmailHistory.objects.get(batch__category="balance_statement")
        self.assertEqual(history.organization, self.alpha)
        self.assertEqual(history.batch.organization, self.alpha)
        self.assertEqual(history.batch.initiated_by, self.user)
        self.assertEqual(history.status, EmailHistory.STATUS_ACCEPTED)
        self.assertTrue(history.body_retained)
        self.assertEqual(history.subject, message.subject)
        self.assertEqual(history.body_text, message.body)
        self.assertIn("Please review", history.body_html)
        self.assertIn("Past Due", history.body_html)
        self.assertIn("125.00", history.body_html)
        addresses = history.addresses.filter(kind=EmailHistoryAddress.KIND_TO)
        self.assertEqual(
            {address.email_address for address in addresses},
            {self.parent.personal_email, second_parent.personal_email},
        )
        self.assertTrue(
            all(address.organization == self.alpha for address in addresses)
        )

        response = self.client.get(reverse("email_history_list"), HTTP_HOST=self.host)
        self.assertIn(history, response.context["history_entries"])
        detail = self.client.get(
            reverse("email_history_detail", args=[history.pk]), HTTP_HOST=self.host
        )
        self.assertContains(detail, "Please review")
        self.assertContains(detail, "Past Due")
        foreign_detail = self.client.get(
            reverse("email_history_detail", args=[history.pk]), HTTP_HOST=self.beta_host
        )
        self.assertNotEqual(foreign_detail.status_code, 200)
        self.assertNotIn(b"Please review", foreign_detail.content)

    @override_settings(FILE_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_preview_balance_email_is_not_saved_in_history(self):
        mail.outbox = []

        self.post_statement(test_email="preview@example.test")

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["preview@example.test"])
        self.assertFalse(EmailHistory.objects.filter(organization=self.alpha).exists())

    def test_past_due_filter_and_email_statement(self):
        today = timezone.localdate()
        self.fee.due_date = today - timedelta(days=1)
        self.fee.save(update_fields=["due_date"])
        Fee.objects.create(
            organization=self.alpha,
            program=self.program,
            name="Future fee",
            amount=Decimal("50.00"),
            due_date=today + timedelta(days=1),
        )
        future_student = self.make_student(self.alpha, "Future")
        Enrollment.objects.create(
            organization=self.alpha, program=self.program, student=future_student
        )
        Payment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=future_student,
            amount=Decimal("125.00"),
            paid_on=today,
            paid_via="cash",
        )
        AdultStudentRelationship.objects.create(
            organization=self.alpha,
            student=future_student,
            adult=self.make_parent(self.alpha, "future@example.test"),
        )

        response = self.client.get(self.url(), HTTP_HOST=self.host)
        self.assertContains(response, "past due")
        mail.outbox = []
        self.post_statement(recipient_filter="past_due")

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("Past Due", html)
        self.assertIn("125.00", html)
        self.assertIn("Total Balance", html)
        self.assertIn("175.00", html)

        mail.outbox = []
        self.post_statement(
            recipient_filter="past_due", test_email="preview@example.test"
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["preview@example.test"])
        self.assertIn("Past Due", mail.outbox[0].alternatives[0][0])

        self.fee.due_date = today
        self.fee.save(update_fields=["due_date"])
        mail.outbox = []
        response = self.post_statement(
            recipient_filter="past_due", test_email="preview@example.test"
        )
        self.assertEqual(mail.outbox, [])
        self.assertContains(response, "No sample data available")

    def test_preview_uses_local_brand_sender_and_no_bcc(self):
        org_settings = OrganizationSettings.objects.get(organization=self.alpha)
        org_settings.data["email_settings"]["sender_accounts"] = []
        org_settings.save(update_fields=["data"])
        self.post_statement(test_email="preview@example.test")
        self.assertEqual(len(mail.outbox), 1)
        self.assert_message_is_local(
            mail.outbox[0],
            ["preview@example.test"],
            "alpha-sender-default@example.test",
        )

    def test_local_named_sender_works_for_actual_and_preview(self):
        for preview in (False, True):
            with self.subTest(preview=preview):
                mail.outbox = []
                extra = {"test_email": "preview@example.test"} if preview else {}
                self.post_statement(from_account="alpha-sender", **extra)
                self.assertEqual(len(mail.outbox), 1)
                self.assertIn("alpha-sender@example.test", mail.outbox[0].from_email)
                self.assertEqual(
                    mail.outbox[0].to,
                    ["preview@example.test" if preview else self.parent.personal_email],
                )

    def test_local_assignment_payment_and_sliding_scale_remain_usable(self):
        FeeAssignment.objects.create(
            organization=self.alpha, fee=self.fee, student=self.student
        )
        Payment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.student,
            amount=Decimal("25.00"),
            paid_on=timezone.localdate(),
            paid_via="cash",
        )
        SlidingScale.objects.create(
            organization=self.alpha,
            student=self.student,
            status=SlidingScale.STATUS_APPROVED,
            percent=Decimal("20.00"),
        )
        mail.outbox = []
        response = self.client.get(self.url(), HTTP_HOST=self.host)
        self.assertContains(response, "Alpha Student ($75.00)")
        self.post_statement(recipient_filter="individual", student=str(self.student.pk))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])
        self.assertIn("75.00", mail.outbox[0].alternatives[0][0])

    def test_unconfigured_tenant_can_use_platform_default_sender(self):
        OrganizationSettings.objects.filter(organization=self.alpha).update(
            data={"email_settings": {}}
        )
        self.post_statement()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("platform@example.test", mail.outbox[0].from_email)

    def test_foreign_adult_and_relationship_owner_are_not_recipients(self):
        foreign_rel = AdultStudentRelationship.objects.create(
            organization=self.alpha, student=self.student, adult=self.foreign_parent
        )
        self.student.primary_contact_relationship = foreign_rel
        self.student.save(update_fields=["primary_contact_relationship"])
        wrong_owner = self.make_parent(self.alpha, "wrong-owner@example.test")
        AdultStudentRelationship.objects.create(
            organization=self.beta, student=self.student, adult=wrong_owner
        )
        mail.outbox = []
        self.post_statement()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.parent.personal_email])

    def assert_unsafe_financial_data_is_unavailable(self):
        with self.subTest(check="choice label"):
            response = self.client.get(self.url(), HTTP_HOST=self.host)
            field = response.context["form"].fields["student"]
            label = field.label_from_instance(self.student)
            self.assertIn("unavailable", label.lower())
            self.assertNotIn("$", label)
            self.assertNotIn("Local tuition", label)
        for recipient_filter in (
            "all",
            "non_zero",
            "positive",
            "past_due",
            "individual",
        ):
            for preview in (False, True):
                with self.subTest(recipient_filter=recipient_filter, preview=preview):
                    mail.outbox = []
                    extra = {"student": str(self.student.pk)}
                    if preview:
                        extra["test_email"] = "preview@example.test"
                    self.post_statement(recipient_filter=recipient_filter, **extra)
                    self.assertEqual(mail.outbox, [])

    def test_foreign_owned_fee_makes_balance_unavailable(self):
        Fee.objects.filter(pk=self.fee.pk).update(organization=self.beta)
        self.assert_unsafe_financial_data_is_unavailable()

    def test_foreign_owned_assignment_makes_balance_unavailable(self):
        FeeAssignment.objects.create(
            organization=self.beta, fee=self.fee, student=self.student
        )
        self.assert_unsafe_financial_data_is_unavailable()

    def test_assignment_to_foreign_student_makes_balance_unavailable(self):
        FeeAssignment.objects.create(
            organization=self.alpha, fee=self.fee, student=self.foreign_student
        )
        self.assert_unsafe_financial_data_is_unavailable()

    def test_assignment_to_unenrolled_local_student_makes_balance_unavailable(self):
        student = Student.objects.create(
            organization=self.alpha, legal_first_name="Unenrolled", last_name="Student"
        )
        FeeAssignment.objects.create(
            organization=self.alpha, fee=self.fee, student=student
        )
        self.assert_unsafe_financial_data_is_unavailable()

    def test_assignment_with_foreign_owned_enrollment_makes_balance_unavailable(self):
        student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Wrong Enrollment",
            last_name="Student",
        )
        Enrollment.objects.create(
            organization=self.beta, program=self.program, student=student, active=True
        )
        FeeAssignment.objects.create(
            organization=self.alpha, fee=self.fee, student=student
        )
        self.assert_unsafe_financial_data_is_unavailable()

    def test_foreign_owned_payment_makes_balance_unavailable(self):
        Payment.objects.create(
            organization=self.beta,
            program=self.program,
            student=self.student,
            amount=Decimal("25.00"),
            paid_on=timezone.localdate(),
            paid_via="cash",
        )
        mail.outbox = []
        self.assert_unsafe_financial_data_is_unavailable()

    def test_foreign_owned_approved_sliding_scale_makes_balance_unavailable(self):
        SlidingScale.objects.create(
            organization=self.beta,
            student=self.student,
            status=SlidingScale.STATUS_APPROVED,
            percent=Decimal("50.00"),
        )
        mail.outbox = []
        self.assert_unsafe_financial_data_is_unavailable()

    def test_missing_organization_context_is_rejected(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                factory = RequestFactory()
                data = {
                    "program": str(self.program.pk),
                    "subject": "Balance statement",
                    "recipient_filter": "all",
                    "from_account": "DEFAULT",
                }
                request = getattr(factory, method.lower())(self.url(), data)
                request.user = self.user
                request.organization = None
                request.session = {}
                request._messages = FallbackStorage(request)
                mail.outbox = []
                try:
                    response = ProgramEmailBalancesView.as_view()(
                        request, pk=self.program.pk
                    )
                except Http404:
                    continue
                self.assertNotIn(b"Alpha Student", response.content)
                self.assertEqual(mail.outbox, [])

    def test_non_lead_role_cannot_view_or_send(self):
        user = User.objects.create_user(username="balance-parent")
        UserOrganizationMembership.objects.create(
            organization=self.alpha, user=user, role="Parent", is_active=True
        )
        scoped_login(
            self.client,
            user,
            organization=self.alpha,
            host=self.host,
        )
        response = self.client.get(self.url(), HTTP_HOST=self.host)
        self.assertNotIn(b"Alpha Student ($125.00)", response.content)
        self.post_statement()
        self.assertEqual(mail.outbox, [])
