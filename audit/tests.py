import json
import logging
from pathlib import Path

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.forms import modelform_factory
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.views.generic.edit import CreateView, UpdateView

from applications.models import Application
from audit.events import AuditEvent
from audit.logging_handlers import AuditStderrHandler, AuditStdoutHandler
from audit.models import AuditLog
from audit.service import log_deletion, log_event
from momentum.test_runner import get_default_organization
from momentum.tests.scoped_auth import scoped_login
from orders.models import Order, OrderItem, Vendor
from organizations.models import UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Fee,
    Payment,
    Program,
    ProgramFeature,
    School,
    SchoolDistrict,
    Student,
)
from programs.views.mixins import LogFormSaveMixin

User = get_user_model()


def _add_membership(user, role):
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=get_default_organization(),
        role=role,
        defaults={"is_active": True},
    )


def _scoped_test_login(client, user, *, platform=False):
    if platform:
        return scoped_login(client, user, platform=True)
    organization = get_default_organization()
    update_organization_settings(
        organization, dict(org_account_enabled=True, org_email_domain="example.test")
    )
    return scoped_login(
        client,
        user,
        organization=organization,
        host="testserver",
        login_email=f"{user.username}@example.test",
    )


class FormAuditCoverageTests(TestCase):
    def test_create_and_update_are_audited_without_logging_values(self):
        organization = get_default_organization()
        user = User.objects.create_user(username="form-audit-user")
        form_class = modelform_factory(School, fields=["name", "city"])

        class SchoolCreate(LogFormSaveMixin, CreateView):
            model = School
            success_url = "/"

            def form_valid(self, form):
                form.instance.organization = self.request.organization
                return super().form_valid(form)

        class SchoolUpdate(LogFormSaveMixin, UpdateView):
            model = School
            success_url = "/"

        factory = RequestFactory()
        create = factory.post("/", {"name": "Private School", "city": "Old City"})
        create.organization = organization
        create.user = user
        with self.assertLogs("programs.forms", level="INFO") as forms_log:
            with self.assertLogs("audit", level="INFO") as audit_log:
                response = SchoolCreate.as_view(form_class=form_class)(create)
        self.assertEqual(response.status_code, 302)
        school = School.objects.get(organization=organization, name="Private School")
        created = AuditLog.objects.get(
            event=AuditEvent.RECORD_CREATED,
            resource_id=str(school.pk),
            resource_type="School",
        )
        self.assertEqual(created.organization, organization)
        self.assertEqual(created.after["city"], "Old City")
        self.assertNotIn("Old City", " ".join(forms_log.output + audit_log.output))
        self.assertNotIn(
            "Private School", " ".join(forms_log.output + audit_log.output)
        )

        update = factory.post("/", {"name": "Private School", "city": "New City"})
        update.organization = organization
        update.user = user
        with self.assertLogs("programs.forms", level="INFO") as forms_log:
            with self.assertLogs("audit", level="INFO") as audit_log:
                response = SchoolUpdate.as_view(form_class=form_class)(
                    update, pk=school.pk
                )
        self.assertEqual(response.status_code, 302)
        changed = AuditLog.objects.get(
            event=AuditEvent.RECORD_UPDATED,
            resource_id=str(school.pk),
            resource_type="School",
        )
        self.assertEqual(changed.organization, organization)
        self.assertEqual(changed.before["city"], "Old City")
        self.assertEqual(changed.after["city"], "New City")
        self.assertNotIn("New City", " ".join(forms_log.output + audit_log.output))
        self.assertNotIn("Old City", " ".join(forms_log.output + audit_log.output))

    def test_program_fee_and_payment_edits_are_tenant_attributed(self):
        organization = get_default_organization()
        user = User.objects.create_user(username="financial-audit-user")
        program = Program.objects.create(organization=organization, name="Old Program")
        student = Student.objects.create(
            organization=organization, legal_first_name="Test", last_name="Student"
        )
        Enrollment.objects.create(
            organization=organization, program=program, student=student
        )
        fee = Fee.objects.create(
            organization=organization, program=program, name="Fee", amount="10.00"
        )
        payment = Payment.objects.create(
            organization=organization,
            program=program,
            student=student,
            amount="20.00",
            paid_on="2026-01-01",
        )
        cases = (
            (program, "name", "New Program", "Old Program", "New Program"),
            (fee, "amount", "11.00", "10.00", "11.00"),
            (payment, "amount", "21.00", "20.00", "21.00"),
        )
        for instance, field, value, before, after in cases:
            with self.subTest(model=type(instance).__name__):
                form_class = modelform_factory(type(instance), fields=[field])

                class RecordUpdate(LogFormSaveMixin, UpdateView):
                    model = type(instance)
                    success_url = "/"

                request = RequestFactory().post("/", {field: value})
                request.organization = organization
                request.user = user
                response = RecordUpdate.as_view(form_class=form_class)(
                    request, pk=instance.pk
                )
                self.assertEqual(response.status_code, 302)
                entry = AuditLog.objects.get(
                    organization=organization,
                    event=AuditEvent.RECORD_UPDATED,
                    resource_type=type(instance).__name__,
                    resource_id=str(instance.pk),
                )
                self.assertEqual(entry.before[field], before)
                self.assertEqual(entry.after[field], after)

    def test_sensitive_audit_fields_remain_redacted_in_database_and_logs(self):
        organization = get_default_organization()
        school = School.objects.create(organization=organization, name="Audit School")
        request = RequestFactory().get("/")
        request.organization = organization
        request.user = User.objects.create_user(username="redaction-audit-user")
        with self.assertLogs("audit", level="INFO") as logs:
            entry = log_event(
                request=request,
                event=AuditEvent.RECORD_UPDATED,
                resource=school,
                before={"medical_notes": "private old value"},
                after={"medical_notes": "private new value"},
            )
        self.assertEqual(entry.before["medical_notes"], "[REDACTED]")
        self.assertEqual(entry.after["medical_notes"], "[REDACTED]")
        self.assertNotIn("private old value", " ".join(logs.output))
        self.assertNotIn("private new value", " ".join(logs.output))

    @override_settings(FILE_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_profile_edit_redacts_encrypted_medical_values(self):
        organization = get_default_organization()
        student = Student.objects.create(
            organization=organization,
            legal_first_name="Old name",
            last_name="Student",
            allergies="old private medical value",
        )
        form_class = modelform_factory(
            Student, fields=["legal_first_name", "allergies"]
        )

        class StudentUpdate(LogFormSaveMixin, UpdateView):
            model = Student
            success_url = "/"

        request = RequestFactory().post(
            "/",
            {"legal_first_name": "New name", "allergies": "new private medical value"},
        )
        request.organization = organization
        request.user = User.objects.create_user(username="medical-form-audit")
        with self.assertLogs("programs.forms", level="INFO") as forms_log:
            with self.assertLogs("audit", level="INFO") as audit_log:
                response = StudentUpdate.as_view(form_class=form_class)(
                    request, pk=student.pk
                )
        self.assertEqual(response.status_code, 302)
        entry = AuditLog.objects.get(
            organization=organization,
            event=AuditEvent.CONTACT_INFO_UPDATED,
            resource_type="Student",
            resource_id=str(student.pk),
        )
        self.assertEqual(entry.before["legal_first_name"], "Old name")
        self.assertEqual(entry.after["legal_first_name"], "New name")
        self.assertEqual(entry.before["allergies"], "[REDACTED]")
        self.assertEqual(entry.after["allergies"], "[REDACTED]")
        output = " ".join(forms_log.output + audit_log.output)
        self.assertNotIn("old private medical value", output)
        self.assertNotIn("new private medical value", output)


class AuditLogTest(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        # Admin user
        self.admin_user = User.objects.create_superuser(
            username="admin", email="admin@example.com", password="password"
        )  # nosec B106
        # Lead mentor user
        self.lead_user = User.objects.create_user(
            username="lead",
            email="lead@example.com",
            password="password",
            is_staff=True,
        )  # nosec B106
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user.groups.add(self.lead_group)
        self.lead_group.permissions.add(
            Permission.objects.get(
                codename="review_application",
                content_type__app_label="applications",
            )
        )
        _add_membership(self.lead_user, "LeadMentor")

        self.program = Program.objects.create(
            name="Test Program", start_date="2024-01-01", end_date="2024-12-31"
        )

    def test_log_event_manual(self):
        log_event(
            event=AuditEvent.ACCOUNT_CREATED,
            resource=self.lead_user,
            notes="Manual log test",
        )
        log = AuditLog.objects.filter(event=AuditEvent.ACCOUNT_CREATED).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.notes, "Manual log test")
        self.assertEqual(log.resource_repr, str(self.lead_user))

    def test_account_deactivation_signal(self):
        user = User.objects.create_user(username="testuser", email="test@example.com")
        user.is_active = False
        user.save()

        log = AuditLog.objects.filter(
            event=AuditEvent.ACCOUNT_DEACTIVATED, resource_id=str(user.pk)
        ).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.after["is_active"], False)

    def test_role_change_signal(self):
        user = User.objects.create_user(username="staffuser", email="staff@example.com")
        user.is_staff = True
        user.save()

        log = AuditLog.objects.filter(
            event=AuditEvent.ROLE_CHANGED, resource_id=str(user.pk)
        ).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.after["is_staff"], True)

    def test_admission_decision_logging(self):
        app = Application.objects.create(
            email="applicant@example.com",
            program=self.program,
            status=Application.Status.SUBMITTED,
            data={"step5-student": {"legal_first_name": "Applicant"}},
        )

        _scoped_test_login(self.client, self.lead_user)
        url = reverse(
            "application_review_approve", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)

        log = AuditLog.objects.filter(
            event=AuditEvent.ADMISSION_DECISION, resource_id=str(app.pk)
        ).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.after["status"], Application.Status.APPROVED)

    def test_audit_admin_access(self):
        url = "/admin/audit/auditlog/"

        # A tenant role has no organization context on the global admin route.
        _scoped_test_login(self.client, self.lead_user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

        # Only platform superusers can view the cross-organization audit log.
        _scoped_test_login(self.client, self.admin_user, platform=True)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        # A staff account without platform-superuser access remains denied.
        other_user = User.objects.create_user(
            username="other", email="other@example.com", is_staff=True
        )
        _add_membership(other_user, "Staff")
        _scoped_test_login(self.client, other_user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_audit_export_csv(self):
        log_event(
            event=AuditEvent.ACCOUNT_CREATED,
            resource=self.lead_user,
            notes="Export test",
        )

        _scoped_test_login(self.client, self.admin_user, platform=True)
        url = "/admin/audit/auditlog/export/"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        content = response.content.decode()
        self.assertIn("Export test", content)
        self.assertIn("ACCOUNT_CREATED", content)


class AuthenticationAuditLogTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", email="testuser@example.com", password="password123"
        )  # nosec B106
        self.mentor = User.objects.create_user(
            username="mentor",
            email="mentor@example.com",
            password="password123",
            is_staff=True,
        )  # nosec B106
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.mentor.groups.add(lm_group)
        _add_membership(self.mentor, "LeadMentor")

        Adult.objects.create(
            user=self.mentor,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )

        self.student = Student.objects.create(
            legal_first_name="Jane", last_name="Doe", graduation_year=2025
        )
        self.parent = Adult.objects.create(legal_first_name="John", last_name="Doe")

    def test_login_logging(self):
        self.client.login(username="testuser", password="password123")  # nosec B106
        log = AuditLog.objects.filter(
            event=AuditEvent.USER_LOGIN, actor=self.user
        ).first()
        self.assertIsNotNone(log, "Login should be logged")
        self.assertEqual(log.outcome, AuditLog.SUCCESS)

    def test_logout_logging(self):
        self.client.login(username="testuser", password="password123")  # nosec B106
        self.client.logout()
        log = AuditLog.objects.filter(
            event=AuditEvent.USER_LOGOUT, actor=self.user
        ).first()
        self.assertIsNotNone(log, "Logout should be logged")

    def test_login_failure_logging(self):
        self.client.login(username="testuser", password="wrongpassword")  # nosec B106
        log = AuditLog.objects.filter(event=AuditEvent.LOGIN_FAILED).first()
        self.assertIsNotNone(log, "Failed login should be logged")
        self.assertEqual(log.outcome, AuditLog.FAILURE)

    def test_mentor_view_student_detail(self):
        _scoped_test_login(self.client, self.mentor)
        url = reverse("student_detail", kwargs={"pk": self.student.pk})
        response = self.client.get(url, HTTP_REFERER="http://testserver/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Mentor and Lead Mentor views of student profiles are logged for safety and compliance.",
        )
        self.assertContains(response, "Edit Profile")
        self.assertContains(response, "Attendance Log")
        self.assertContains(response, "Hours Chart")
        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            actor=self.mentor,
            resource_type="Student",
            resource_id=str(self.student.pk),
        ).first()
        self.assertIsNotNone(log, "Mentor viewing student detail should be logged")

    def test_mentor_role_view_student_detail(self):
        mentor = User.objects.create_user(
            username="regular_mentor",
            email="regular_mentor@example.com",
            password="password123",
            is_staff=True,
        )  # nosec B106
        mentor_group, _ = Group.objects.get_or_create(name="Mentor")
        mentor.groups.add(mentor_group)
        _add_membership(mentor, "Mentor")

        _scoped_test_login(self.client, mentor)
        url = reverse("student_detail", kwargs={"pk": self.student.pk})
        response = self.client.get(url, HTTP_REFERER="http://testserver/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Mentor and Lead Mentor views of student profiles are logged for safety and compliance.",
        )
        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            actor=mentor,
            resource_type="Student",
            resource_id=str(self.student.pk),
        ).first()
        self.assertIsNotNone(log, "Mentor viewing student detail should be logged")

    def test_mentor_view_parent_edit(self):
        from django.contrib.auth.models import Permission

        change_adult_perm = Permission.objects.get(
            codename="change_adult", content_type__app_label="programs"
        )
        self.mentor.user_permissions.add(change_adult_perm)

        _scoped_test_login(self.client, self.mentor)
        url = reverse("adult_edit", kwargs={"pk": self.parent.pk})
        response = self.client.get(url, HTTP_REFERER="http://testserver/")
        self.assertEqual(response.status_code, 200)
        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            actor=self.mentor,
            resource_type="Adult",
            resource_id=str(self.parent.pk),
        ).first()
        self.assertIsNotNone(log, "Mentor viewing parent data should be logged")

    def test_non_mentor_view_no_log(self):
        regular_user = User.objects.create_user(
            username="regular", email="reg@example.com"
        )
        _add_membership(regular_user, "Parent")
        Adult.objects.create(
            user=regular_user,
            legal_first_name="Regular",
            last_name="User",
            is_parent=True,
        )
        _scoped_test_login(self.client, regular_user)
        url = reverse("student_detail", kwargs={"pk": self.student.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW, actor=regular_user
        ).first()
        self.assertIsNone(
            log,
            "Regular user viewing data should not be logged under SENSITIVE_DATA_VIEW",
        )


class AuditLoggingPrivacyTest(TestCase):
    def test_audit_failure_does_not_log_sensitive_values(self):
        # Simulate an exception during save that includes sensitive-looking content
        from unittest.mock import patch

        from audit.events import AuditEvent
        from audit.service import log_event

        sensitive_msg = "ValueError: password=secret123 should not appear"

        with patch("audit.models.AuditLog.save", side_effect=Exception(sensitive_msg)):
            # Use a real model instance as the resource to avoid unrelated AttributeError
            from django.contrib.auth import get_user_model

            User = get_user_model()
            dummy = User.objects.create_user(username="dummy", email="d@e.co")

            # Capture logs from the 'audit' logger
            with self.assertLogs("audit", level="ERROR") as cm:
                result = log_event(event=AuditEvent.PASSWORD_RESET, resource=dummy)

        output = "\n".join(cm.output)
        # Ensure function swallowed the error and returned None
        self.assertIsNone(result)
        # Ensure the sensitive content is not present in logs
        self.assertNotIn("password=secret123", output)
        # Ensure no traceback leaked
        self.assertNotIn("Traceback (most recent call last)", output)
        # Event should be logged as its enum name label only, not as raw object
        self.assertIn("event=PASSWORD_RESET", output)
        self.assertNotRegex(output, r"<AuditEvent\\.PASSWORD_RESET>")


class AuditLogConsoleSuppressionTest(TestCase):
    """
    While running unit tests, the 'audit' logger must not echo records to the
    console (stdout/stderr). Development-mode console output is intentional, but
    it pollutes the output of `python manage.py test`.
    """

    def test_audit_logger_does_not_reach_console_during_tests(self):
        logger = logging.getLogger("audit")

        # No stdout/stderr handlers wired up during test runs.
        handler_types = [type(h) for h in logger.handlers]
        self.assertNotIn(AuditStdoutHandler, handler_types)
        self.assertNotIn(AuditStderrHandler, handler_types)

        # Records must not bubble up to the root console handler.
        self.assertFalse(logger.propagate)

        # INFO (success) / WARNING (failure) records are suppressed outright.
        self.assertGreaterEqual(logger.level, logging.WARNING)


class GuardianRemovedSignalTest(TestCase):
    """Tests that deleting an AdultStudentRelationship emits GUARDIAN_REMOVED."""

    def setUp(self):
        self.student = Student.objects.create(
            legal_first_name="Jane", last_name="Doe", graduation_year=2026
        )
        self.adult = Adult.objects.create(
            legal_first_name="John", last_name="Doe", is_parent=True
        )
        self.relationship = AdultStudentRelationship.objects.create(
            adult=self.adult,
            student=self.student,
            relationship_to_student="parent",
        )

    def test_delete_relationship_emits_guardian_removed(self):
        rel_pk = self.relationship.pk
        self.relationship.delete()

        log = AuditLog.objects.filter(
            event=AuditEvent.GUARDIAN_REMOVED,
            resource_type="AdultStudentRelationship",
            resource_id=str(rel_pk),
        ).first()
        self.assertIsNotNone(log, "GUARDIAN_REMOVED should be emitted on delete")
        self.assertIn("John Doe", log.notes)
        self.assertIn("Jane Doe", log.notes)

    def test_queryset_delete_emits_guardian_removed(self):
        rel_pk = self.relationship.pk
        AdultStudentRelationship.objects.filter(pk=rel_pk).delete()

        log = AuditLog.objects.filter(
            event=AuditEvent.GUARDIAN_REMOVED,
            resource_type="AdultStudentRelationship",
            resource_id=str(rel_pk),
        ).first()
        self.assertIsNotNone(
            log, "GUARDIAN_REMOVED should be emitted on queryset delete"
        )

    def test_m2m_set_triggers_guardian_removed(self):
        """Simulates what StudentForm.save() does: adults.set(selected)."""
        student2 = Student.objects.create(
            legal_first_name="Jim", last_name="Doe", graduation_year=2027
        )
        adult2 = Adult.objects.create(
            legal_first_name="Jane", last_name="Smith", is_parent=True
        )
        # student2 is related to BOTH adults initially
        AdultStudentRelationship.objects.create(
            adult=adult2, student=student2, relationship_to_student="parent"
        )
        rel = AdultStudentRelationship.objects.create(
            adult=self.adult, student=student2, relationship_to_student="parent"
        )
        rel_pk = rel.pk

        # Now call adults.set() which should remove the first adult
        student2.adults.set([adult2])

        log = AuditLog.objects.filter(
            event=AuditEvent.GUARDIAN_REMOVED,
            resource_type="AdultStudentRelationship",
            resource_id=str(rel_pk),
        ).first()
        self.assertIsNotNone(log, "GUARDIAN_REMOVED should fire for m2m set removals")


class SensitiveDataViewProgramContextTest(TestCase):
    """Tests that SENSITIVE_DATA_VIEW notes include program scope info."""

    def setUp(self):
        self.mentor_user = User.objects.create_user(
            username="mentorctx",
            email="mentorctx@example.com",
            password="password123",  # nosec B106
            is_staff=True,
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.mentor_user.groups.add(lm_group)
        _add_membership(self.mentor_user, "LeadMentor")
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="Context",
            is_mentor=True,
        )

        self.program_a = Program.objects.create(
            name="Robotics", start_date="2024-01-01", end_date="2024-12-31"
        )
        self.program_b = Program.objects.create(
            name="CyberPatriot", start_date="2024-01-01", end_date="2024-12-31"
        )

        self.student = Student.objects.create(
            legal_first_name="Jane", last_name="Ctx", graduation_year=2026
        )
        Enrollment.objects.create(student=self.student, program=self.program_a)
        Enrollment.objects.create(student=self.student, program=self.program_b)

    def test_notes_include_student_programs(self):
        _scoped_test_login(self.client, self.mentor_user)
        url = reverse("student_detail", kwargs={"pk": self.student.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            actor=self.mentor_user,
            resource_type="Student",
        ).first()
        self.assertIsNotNone(log)
        self.assertIn("Robotics", log.notes)
        self.assertIn("CyberPatriot", log.notes)

    def test_notes_include_scope_label(self):
        _scoped_test_login(self.client, self.mentor_user)
        url = reverse("student_detail", kwargs={"pk": self.student.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        log = AuditLog.objects.filter(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            actor=self.mentor_user,
        ).first()
        self.assertIsNotNone(log)
        self.assertIn("SCOPE:", log.notes)


class AuditDigestCommandTest(TestCase):
    """Tests for the audit_digest management command."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="digestuser", email="digest@example.com"
        )

    def test_diagnostics_only_report_aggregate(self):
        from io import StringIO

        from django.core.management import call_command

        with self.assertLogs("momentum.scheduled_jobs", level="INFO") as logs:
            call_command("audit_digest", stdout=StringIO())
        start, end = [record.getMessage() for record in logs.records]
        run_id = start.split("run_id=")[1].split()[0]
        self.assertIn(f"run_id={run_id}", end)
        self.assertIn("flagged=0", end)
        self.assertNotIn(self.user.username, start + end)

    def test_command_runs_without_error(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("audit_digest", "--days", "7", stdout=out)
        output = out.getvalue()
        self.assertIn("Audit Digest", output)

    def test_command_detects_login_failures(self):
        from io import StringIO

        from django.core.management import call_command

        # Create some failed logins
        for i in range(5):
            AuditLog.objects.create(
                event=AuditEvent.LOGIN_FAILED,
                resource_type="User",
                resource_id="0",
                resource_repr=f"Non-existent user: bad{i}@example.com",
                ip_address="10.0.0.1",
                outcome=AuditLog.FAILURE,
            )

        out = StringIO()
        call_command("audit_digest", "--days", "7", "--threshold", "3", stdout=out)
        output = out.getvalue()
        self.assertIn("10.0.0.1", output)

    def test_command_detects_privilege_changes(self):
        from io import StringIO

        from django.core.management import call_command

        AuditLog.objects.create(
            event=AuditEvent.ROLE_CHANGED,
            resource_type="User",
            resource_id=str(self.user.pk),
            resource_repr=str(self.user),
            before={"is_staff": False},
            after={"is_staff": True},
            actor=self.user,
        )

        out = StringIO()
        call_command("audit_digest", "--days", "7", stdout=out)
        output = out.getvalue()
        self.assertIn("ROLE_CHANGED", output)

    def test_command_detects_guardian_removals(self):
        from io import StringIO

        from django.core.management import call_command

        AuditLog.objects.create(
            event=AuditEvent.GUARDIAN_REMOVED,
            resource_type="AdultStudentRelationship",
            resource_id="999",
            resource_repr="John Doe - parent to Jane Doe",
            notes="Guardian John Doe removed from student Jane Doe.",
        )

        out = StringIO()
        call_command("audit_digest", "--days", "7", stdout=out)
        output = out.getvalue()
        self.assertIn("GUARDIAN REMOVALS", output)
        self.assertIn("John Doe - parent to Jane Doe", output)


class AuditUtilsTest(TestCase):
    """Tests for audit/utils.py unified query helpers."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="timelineuser", email="timeline@example.com"
        )

    def test_get_actor_timeline(self):
        from audit.utils import get_actor_timeline

        AuditLog.objects.create(
            event=AuditEvent.USER_LOGIN,
            resource_type="User",
            resource_id=str(self.user.pk),
            resource_repr=str(self.user),
            actor=self.user,
        )
        AuditLog.objects.create(
            event=AuditEvent.USER_LOGOUT,
            resource_type="User",
            resource_id=str(self.user.pk),
            resource_repr=str(self.user),
            actor=self.user,
        )

        timeline = get_actor_timeline(self.user, hours=1)
        self.assertEqual(timeline.count(), 2)

    def test_detect_session_anomalies_no_data(self):
        from audit.utils import detect_session_anomalies

        anomalies = detect_session_anomalies(hours=24)
        self.assertEqual(anomalies.count(), 0)

    def test_detect_session_anomalies_finds_mismatched_ips(self):
        from audit.utils import detect_session_anomalies

        AuditLog.objects.create(
            event=AuditEvent.USER_LOGIN,
            resource_type="User",
            resource_id=str(self.user.pk),
            resource_repr=str(self.user),
            actor=self.user,
            session_id="sess_abc123",
            ip_address="192.168.1.1",
        )
        AuditLog.objects.create(
            event=AuditEvent.USER_LOGIN,
            resource_type="User",
            resource_id=str(self.user.pk),
            resource_repr=str(self.user),
            actor=self.user,
            session_id="sess_abc123",
            ip_address="10.0.0.1",
        )

        anomalies = detect_session_anomalies(hours=1)
        self.assertGreater(anomalies.count(), 0)


def _grant_permission(user, codename):
    perm = Permission.objects.get(codename=codename)
    user.user_permissions.add(perm)
    return perm


class LogDeletionServiceTests(TestCase):
    """``log_deletion`` writes an immutable RECORD_DELETED entry with a snapshot."""

    def test_records_entry_with_before_snapshot(self):
        student = Student.objects.create(
            legal_first_name="Del", last_name="Eted", graduation_year=2030
        )

        entry = log_deletion(
            resource=student,
            before={"name": str(student)},
            notes="Deleted in a test.",
        )

        self.assertIsNotNone(entry)
        self.assertEqual(entry.event, AuditEvent.RECORD_DELETED)
        self.assertEqual(entry.resource_type, "Student")
        self.assertEqual(entry.resource_id, str(student.pk))
        self.assertEqual(entry.before, {"name": str(student)})
        self.assertIn("Deleted in a test.", entry.notes)

    def test_default_notes_are_generated(self):
        student = Student.objects.create(
            legal_first_name="No", last_name="Notes", graduation_year=2030
        )
        entry = log_deletion(resource=student)
        self.assertIn("deleted", entry.notes.lower())


class AuditedDeleteMixinViewTests(TestCase):
    """The mixin logs RECORD_DELETED before a generic DeleteView removes the row."""

    def setUp(self):
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="orders", defaults={"name": "Order Requests"}
        )
        self.program = Program.objects.create(name="Orders Program", active=True)
        self.program.features.add(self.feature)

        self.lead = User.objects.create_user(
            username="lead_mixin", password="password123"  # nosec B106
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead.groups.add(lm_group)
        _add_membership(self.lead, "LeadMentor")
        _scoped_test_login(self.client, self.lead)

    def test_vendor_delete_logs_record_deleted(self):
        vendor = Vendor.objects.create(
            name="Acme Parts", website="https://acme.example.com"
        )
        url = reverse("orders:vendor_delete", args=[self.program.pk, vendor.pk])
        response = self.client.post(url)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Vendor.objects.filter(pk=vendor.pk).exists())

        log = AuditLog.objects.filter(
            event=AuditEvent.RECORD_DELETED,
            resource_type="Vendor",
            resource_id=str(vendor.pk),
        ).first()
        self.assertIsNotNone(log, "Vendor delete should log RECORD_DELETED")
        self.assertEqual(log.before["name"], "Acme Parts")
        self.assertEqual(log.actor, self.lead)

    def test_order_delete_returns_items_and_logs(self):
        order = Order.objects.create(program=self.program, vendor_name="Acme Parts")
        item = OrderItem.objects.create(
            program=self.program,
            item_name="Hex Driver",
            quantity="1",
            order=order,
        )
        url = reverse("orders:order_delete", args=[self.program.pk, order.pk])
        response = self.client.post(url)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        item.refresh_from_db()
        self.assertIsNone(item.order_id, "Items should return to the request pool")

        log = AuditLog.objects.filter(
            event=AuditEvent.RECORD_DELETED,
            resource_type="Order",
            resource_id=str(order.pk),
        ).first()
        self.assertIsNotNone(log, "Order delete should log RECORD_DELETED")


class DistrictDeleteAuditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="district_admin", password="password123"  # nosec B106
        )
        _add_membership(self.user, "Staff")
        _grant_permission(self.user, "delete_schooldistrict")
        _scoped_test_login(self.client, self.user)

    def test_district_delete_logs_school_count(self):
        district = SchoolDistrict.objects.create(name="North Allegheny SD")
        School.objects.create(name="NA High School", district=district)

        response = self.client.post(
            reverse("school_district_delete", args=[district.pk])
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(SchoolDistrict.objects.filter(pk=district.pk).exists())
        log = AuditLog.objects.filter(
            event=AuditEvent.RECORD_DELETED,
            resource_type="SchoolDistrict",
            resource_id=str(district.pk),
        ).first()
        self.assertIsNotNone(log, "District delete should log RECORD_DELETED")
        self.assertEqual(log.before["name"], "North Allegheny SD")
        self.assertEqual(log.before["school_count"], 1)

    def test_district_confirm_page_renders(self):
        district = SchoolDistrict.objects.create(name="PPS")
        response = self.client.get(
            reverse("school_district_delete", args=[district.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Delete District")


class SchoolMergeAuditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="merge_admin", password="password123"  # nosec B106
        )
        _add_membership(self.user, "Staff")
        _grant_permission(self.user, "change_school")
        _scoped_test_login(self.client, self.user)

    def test_school_merge_logs_records_merged_with_source(self):
        keep = School.objects.create(name="Plum Senior High School")
        source = School.objects.create(name="Plum SHS")
        Student.objects.create(
            legal_first_name="A",
            last_name="Student",
            school=source,
            graduation_year=2027,
        )

        response = self.client.post(
            reverse("school_merge"), {"keep": keep.pk, "source": source.pk}
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(School.objects.filter(pk=source.pk).exists())
        log = AuditLog.objects.filter(
            event=AuditEvent.RECORDS_MERGED,
            actor=self.user,
        ).first()
        self.assertIsNotNone(log, "School merge should log RECORDS_MERGED")
        self.assertEqual(log.before["source_pk"], source.pk)
        self.assertEqual(log.before["source_name"], "Plum SHS")
        self.assertEqual(log.after["keep_pk"], keep.pk)


class EnrollmentToggleAuditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="toggle_admin", password="password123"  # nosec B106
        )
        _add_membership(self.user, "Staff")
        _grant_permission(self.user, "change_student")
        _scoped_test_login(self.client, self.user)
        self.program = Program.objects.create(name="Toggle Program")
        self.student = Student.objects.create(
            legal_first_name="Toggle", last_name="Student", graduation_year=2028
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

    def test_deactivate_logs_enrollment_changed(self):
        response = self.client.post(
            reverse(
                "program_student_deactivate", args=[self.program.pk, self.student.pk]
            )
        )
        self.assertEqual(response.status_code, 302)

        log = AuditLog.objects.filter(
            event=AuditEvent.ENROLLMENT_CHANGED,
            resource_id=str(self.enrollment.pk),
        ).first()
        self.assertIsNotNone(log, "Deactivate should log ENROLLMENT_CHANGED")
        self.assertEqual(log.before["active"], True)
        self.assertEqual(log.after["active"], False)

    def test_activate_logs_enrollment_changed(self):
        self.enrollment.active = False
        self.enrollment.save(update_fields=["active"])

        response = self.client.post(
            reverse("program_student_activate", args=[self.program.pk, self.student.pk])
        )
        self.assertEqual(response.status_code, 302)

        log = (
            AuditLog.objects.filter(
                event=AuditEvent.ENROLLMENT_CHANGED,
                resource_id=str(self.enrollment.pk),
            )
            .order_by("-timestamp")
            .first()
        )
        self.assertIsNotNone(log, "Activate should log ENROLLMENT_CHANGED")
        self.assertEqual(log.before["active"], False)
        self.assertEqual(log.after["active"], True)


class ApplicationDeleteAuditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="app_admin", password="password123"  # nosec B106
        )
        _add_membership(self.user, "LeadMentor")
        ct, _ = ContentType.objects.get_or_create(
            app_label="applications", model="application"
        )
        perm, _ = Permission.objects.get_or_create(
            content_type=ct,
            codename="review_application",
            defaults={"name": "Can review applications"},
        )
        self.user.user_permissions.add(perm)
        _scoped_test_login(self.client, self.user)
        self.app = Application.objects.create(
            email="delete-me@example.com",
            status=Application.Status.SUBMITTED,
            data={
                "step5-student": {"legal_first_name": "Ada", "last_name": "Lovelace"}
            },
        )

    def test_delete_logs_record_deleted(self):
        app_pk = self.app.pk
        app_id = self.app.application_id
        response = self.client.post(
            reverse("application_review_delete", kwargs={"application_id": app_id})
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Application.objects.filter(pk=app_pk).exists())

        log = AuditLog.objects.filter(
            event=AuditEvent.RECORD_DELETED,
            resource_type="Application",
            resource_id=str(app_pk),
        ).first()
        self.assertIsNotNone(log, "Application delete should log RECORD_DELETED")
        self.assertEqual(log.before["application_id"], app_id)
        self.assertEqual(log.actor, self.user)


class ConfirmDialogCoverageTests(TestCase):
    """Destructive buttons/forms must carry the shared js-confirm dialog."""

    def _template(self, rel_path):
        return (Path(settings.BASE_DIR) / "templates" / rel_path).read_text(
            encoding="utf-8"
        )

    def test_sliding_scale_withdraw_has_confirm(self):
        html = self._template("parents/payments.html")
        self.assertIn("js-confirm", html)
        self.assertIn("Withdraw the sliding-scale application", html)

    def test_travel_chaperone_remove_has_confirm(self):
        html = self._template("travel/_parent_chaperones.html")
        self.assertIn("js-confirm", html)
        self.assertIn("Remove {{ cs.adult.display_name }} from chaperoning", html)

    def test_duplicate_application_resume_has_confirm(self):
        html = self._template("applications/step3_duplicate_found.html")
        self.assertIn("js-confirm", html)

    def test_program_settings_team_deletes_have_confirm(self):
        html = self._template("programs/partials/settings/teams.html")
        self.assertIn('data-submit-id="delete-team-{{ team.id }}"', html)

    def test_settings_agreement_delete_posts_agreement_id(self):
        """Regression: the delete form must post agreement_id (the view's key),
        not slug, or the Delete button silently fails."""
        html = self._template("programs/partials/settings/agreements.html")
        self.assertIn('value="delete_agreement"', html)
        self.assertIn('name="agreement_id"', html)

    def test_program_settings_page_renders_confirm_dialogs(self):
        lead = User.objects.create_user(
            username="settings_lead",
            email="settings@example.com",
            password="password123",  # nosec B106
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        lead.groups.add(lm_group)
        _add_membership(lead, "LeadMentor")
        _scoped_test_login(self.client, lead)

        from programs.models import Team

        Team.objects.create(team_type="FRC", number=1, name="Alpha")

        response = self.client.get(reverse("portal_settings"), {"tab": "teams"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js-confirm")
        self.assertContains(response, "delete-team-")


class AuditSanitizationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="audit_sec_user", email="sec@example.com"
        )

    def test_log_event_sanitizes_sensitive_keys(self):
        old_pass = "old_secret_password"  # nosec B105
        tok = "tok_abcdef"
        h = "pbkdf2_sha256$..."
        topsec = "topsecret"
        new_pass = "new_secret_password"  # nosec B105
        before_data = {
            "username": "old_user",
            "password": old_pass,
            "api_key": "key_12345678",
            "token": tok,
            "allergies": "Severe peanut allergy",
            "dietary_restrictions": "Gluten free",
            "medical_notes": "Carries EpiPen",
            "nested": {
                "password_hash": h,
                "secret_key": topsec,
                "normal_field": "keep_me",
            },
            "list_data": [
                {"otp": "123456", "item": "safe"},
                "just_a_string",
            ],
        }
        after_data = {
            "username": "new_user",
            "password": new_pass,
            "safe_field": 42,
        }

        log_event(
            event=AuditEvent.CONTACT_INFO_UPDATED,
            resource=self.user,
            before=before_data,
            after=after_data,
        )

        log = AuditLog.objects.filter(
            event=AuditEvent.CONTACT_INFO_UPDATED, resource_id=str(self.user.pk)
        ).first()
        self.assertIsNotNone(log)

        # Sensitive keys should be redacted
        self.assertEqual(log.before["password"], "[REDACTED]")
        self.assertEqual(log.before["api_key"], "[REDACTED]")
        self.assertEqual(log.before["token"], "[REDACTED]")
        self.assertEqual(log.before["allergies"], "[REDACTED]")
        self.assertEqual(log.before["dietary_restrictions"], "[REDACTED]")
        self.assertEqual(log.before["medical_notes"], "[REDACTED]")
        self.assertEqual(log.before["nested"]["password_hash"], "[REDACTED]")
        self.assertEqual(log.before["nested"]["secret_key"], "[REDACTED]")
        self.assertEqual(log.before["list_data"][0]["otp"], "[REDACTED]")
        self.assertEqual(log.after["password"], "[REDACTED]")

        # Safe keys should remain untouched
        self.assertEqual(log.before["username"], "old_user")
        self.assertEqual(log.before["nested"]["normal_field"], "keep_me")
        self.assertEqual(log.before["list_data"][0]["item"], "safe")
        self.assertEqual(log.before["list_data"][1], "just_a_string")
        self.assertEqual(log.after["username"], "new_user")
        self.assertEqual(log.after["safe_field"], 42)

    def test_log_deletion_sanitizes_sensitive_keys(self):
        del_pass = "secret"  # nosec B105
        log_deletion(
            resource=self.user,
            before={"password": del_pass, "user": "audit_sec_user"},
        )
        log = AuditLog.objects.filter(
            event=AuditEvent.RECORD_DELETED, resource_id=str(self.user.pk)
        ).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.before["password"], "[REDACTED]")
        self.assertEqual(log.before["user"], "audit_sec_user")
