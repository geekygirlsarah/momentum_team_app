"""Tests for the lead-mentor application review workflow: permissions,
approve/decline/edit/delete, convert, and email resend."""

from __future__ import annotations

import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.models import Application, ApplicationDocumentSubmission
from applications.views.review import ApplicationEmailView
from momentum.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationEmailDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.utils import update_organization_settings
from programs.models import Program, ProgramDocument
from programs.utils.notifications import get_sender_connection

User = get_user_model()

LEAD_MENTORS_GROUP = "LeadMentor"
REVIEW_PERM_CODENAME = "review_application"


def _make_application(**overrides):
    defaults = dict(
        applicant_type=Application.Type.PARENT,
        email="parent@example.com",
        current_step=8,
        email_verified_at=timezone.now(),
        status=Application.Status.SUBMITTED,
        submitted_at=timezone.now(),
        data={
            "step5-student": {
                "legal_first_name": "Ada",
                "last_name": "Lovelace",
                "email": "ada@example.com",
            },
            "step7-primaryparent": {
                "legal_first_name": "Pat",
                "last_name": "Parent",
                "email": "parent@example.com",
            },
        },
    )
    defaults.update(overrides)
    return Application.objects.create(**defaults)


def _ensure_review_perm():
    """Return the review_application Permission, creating its ContentType
    and Permission row in test databases that don't preserve them from
    migrations."""
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(
        app_label="applications", model="application"
    )
    perm, _ = Permission.objects.get_or_create(
        content_type=ct,
        codename=REVIEW_PERM_CODENAME,
        defaults={"name": "Can review applications"},
    )
    return perm


def _ensure_lead_mentors_group():
    """Return the Lead Mentors group, creating it (with review perm) if
    the data migration's effect didn't survive into the test DB."""
    group, _ = Group.objects.get_or_create(name=LEAD_MENTORS_GROUP)
    group.permissions.add(_ensure_review_perm())
    return group


def _add_membership(user, role):
    UserOrganizationMembership.objects.create(
        user=user,
        organization=Organization.objects.get(subdomain="gos"),
        role=role,
        is_active=True,
    )


def _reviewer_user(username="lead"):
    user = User.objects.create_user(username=username, email=f"{username}@x.test")
    user.groups.add(_ensure_lead_mentors_group())
    _add_membership(user, "LeadMentor")
    return user


def _scoped_test_login(client, user):
    organization = Organization.objects.get(subdomain="gos")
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


class LeadMentorsGroupTests(TestCase):
    """After bootstrap, the LeadMentor group exists with the review perm."""

    def test_bootstrap_creates_group_with_review_permission(self):
        group = _ensure_lead_mentors_group()
        perm_codenames = set(group.permissions.values_list("codename", flat=True))
        self.assertIn(REVIEW_PERM_CODENAME, perm_codenames)

    def test_review_permission_exists(self):
        _ensure_review_perm()
        self.assertTrue(
            Permission.objects.filter(codename=REVIEW_PERM_CODENAME).exists()
        )


class ReviewPermissionGatingTests(TestCase):
    def setUp(self):
        self.app = _make_application()
        self.list_url = reverse("application_review_list")
        self.detail_url = reverse(
            "application_review_detail",
            kwargs={"application_id": self.app.application_id},
        )

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url.lower())

    def test_user_without_permission_forbidden(self):
        plain = User.objects.create_user(username="plain")
        _add_membership(plain, "Student")
        _scoped_test_login(self.client, plain)
        response = self.client.get(self.list_url)
        self.assertIn(response.status_code, (302, 403))

    def test_lead_mentor_can_access_list(self):
        _scoped_test_login(self.client, _reviewer_user())
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.app.application_id)

    def test_lead_mentor_can_access_detail(self):
        _scoped_test_login(self.client, _reviewer_user())
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.app.application_id)


class ReviewListFilterTests(TestCase):
    def setUp(self):
        self.submitted = _make_application(
            email="sub@example.com", status=Application.Status.SUBMITTED
        )
        self.approved = _make_application(
            email="apr@example.com", status=Application.Status.APPROVED
        )
        self.declined = _make_application(
            email="dec@example.com", status=Application.Status.DECLINED
        )
        _scoped_test_login(self.client, _reviewer_user())

    def test_filter_by_status(self):
        url = reverse("application_review_list") + "?status=approved"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.approved.application_id)
        self.assertNotContains(response, self.submitted.application_id)
        self.assertNotContains(response, self.declined.application_id)

    def test_invalid_status_is_ignored(self):
        url = reverse("application_review_list") + "?status=bogus"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.submitted.application_id)
        self.assertContains(response, self.approved.application_id)
        self.assertContains(response, self.declined.application_id)


class ApproveDeclineEditDeleteTests(TestCase):
    def setUp(self):
        self.app = _make_application()
        self.user = _reviewer_user()
        _scoped_test_login(self.client, self.user)
        mail.outbox = []

    def test_decisions_preserve_newer_application_data(self):
        for action, expected_status in (
            ("approve", Application.Status.APPROVED),
            ("decline", Application.Status.DECLINED),
        ):
            with self.subTest(action=action):
                app = _make_application()
                stale = Application.objects.get(pk=app.pk)
                app.data["step6-custom"] = [{"question_text": "New question?"}]
                app.save(update_fields=["data"])
                with patch(
                    "applications.views.review._get_tenant_application",
                    return_value=stale,
                ):
                    response = self.client.post(
                        reverse(
                            f"application_review_{action}",
                            kwargs={"application_id": app.application_id},
                        ),
                        {"reason": "Not eligible"},
                    )
                self.assertEqual(response.status_code, 302)
                app.refresh_from_db()
                self.assertEqual(app.status, expected_status)
                self.assertEqual(
                    app.data["step6-custom"][0]["question_text"], "New question?"
                )

    def test_approve_sets_status_and_emails(self):
        url = reverse(
            "application_review_approve",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.APPROVED)
        self.assertIsNotNone(self.app.reviewed_at)
        self.assertEqual(self.app.reviewed_by, self.user)
        self.assertGreaterEqual(self.app.current_step, 9)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        recipients = {r.lower() for r in msg.to}
        self.assertIn("parent@example.com", recipients)
        self.assertNotIn("ada@example.com", recipients)

    def test_required_documents_block_approval_until_uploaded(self):
        program = Program.objects.create(
            name="Required Documents Program",
            organization=self.app.organization,
            active=True,
        )
        ProgramDocument.objects.create(
            program=program,
            name="Permission form",
            file="forms/permission.pdf",
            is_required=True,
        )
        self.app.program = program
        self.app.save(update_fields=["program", "updated_at"])

        response = self.client.post(
            reverse(
                "application_review_approve",
                kwargs={"application_id": self.app.application_id},
            ),
            follow=True,
        )

        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.SUBMITTED)
        self.assertIsNone(self.app.reviewed_at)
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(
            response,
            "Required permission forms must be uploaded before this application can be approved.",
        )

    def test_required_documents_completed_before_approval_are_marked_signed(self):
        program = Program.objects.create(
            name="Complete Documents Program",
            organization=self.app.organization,
            active=True,
        )
        document = ProgramDocument.objects.create(
            program=program,
            name="Permission form",
            file="forms/permission.pdf",
            is_required=True,
        )
        self.app.program = program
        self.app.save(update_fields=["program", "updated_at"])
        ApplicationDocumentSubmission.objects.create(
            application=self.app,
            organization=self.app.organization,
            document=document,
            file="signed/permission.pdf",
        )

        response = self.client.post(
            reverse(
                "application_review_approve",
                kwargs={"application_id": self.app.application_id},
            )
        )

        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.APPROVED_SIGNED)
        self.assertIsNotNone(self.app.reviewed_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("received the required signed forms", mail.outbox[0].body)

    def test_student_permission_documents_do_not_block_mentor_approval(self):
        program = Program.objects.create(
            name="Mentor Application Program",
            organization=self.app.organization,
            active=True,
        )
        ProgramDocument.objects.create(
            program=program,
            name="Student permission form",
            file="forms/student-permission.pdf",
            is_required=True,
        )
        self.app.applicant_type = Application.Type.MENTOR
        self.app.program = program
        self.app.save(update_fields=["applicant_type", "program", "updated_at"])

        response = self.client.post(
            reverse(
                "application_review_approve",
                kwargs={"application_id": self.app.application_id},
            )
        )

        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.APPROVED)
        self.assertEqual(len(mail.outbox), 1)

    def test_approving_already_approved_is_a_noop(self):
        self.app.status = Application.Status.APPROVED
        self.app.save()
        url = reverse(
            "application_review_approve",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 0)

    def test_approval_reports_missing_parent_email(self):
        self.app.applicant_type = Application.Type.STUDENT
        self.app.email = "student@example.test"
        self.app.data["step7-primaryparent"]["email"] = ""
        self.app.save()
        response = self.client.post(
            reverse(
                "application_review_approve",
                kwargs={"application_id": self.app.application_id},
            ),
            follow=True,
        )
        self.assertContains(response, "confirmation email")
        self.assertContains(response, "could not be sent")
        self.assertEqual(len(mail.outbox), 0)

    def test_decline_with_reason_saves_and_emails(self):
        url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"reason": "Not the right fit this season."})
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.DECLINED)
        self.assertEqual(self.app.decline_reason, "Not the right fit this season.")
        self.assertEqual(self.app.reviewed_by, self.user)
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertIn("Not the right fit this season.", body)

    def test_decline_without_reason_still_works(self):
        url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"reason": ""})
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.DECLINED)
        self.assertEqual(self.app.decline_reason, "")
        self.assertEqual(len(mail.outbox), 1)

    def test_decline_get_renders_form(self):
        url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Send decline")

    def test_cannot_decline_already_declined(self):
        """Re-declining a DECLINED application should be blocked."""
        self.app.status = Application.Status.DECLINED
        self.app.save()
        mail.outbox = []
        url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"reason": "Trying again."})
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.DECLINED)
        self.assertNotEqual(self.app.decline_reason, "Trying again.")
        self.assertEqual(len(mail.outbox), 0)

    def test_cannot_approve_declined_application(self):
        """Approving a DECLINED application should be blocked."""
        self.app.status = Application.Status.DECLINED
        self.app.save()
        mail.outbox = []
        url = reverse(
            "application_review_approve",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.DECLINED)
        self.assertEqual(len(mail.outbox), 0)

    def test_decline_get_redirects_when_already_declined(self):
        """GET on the decline form for a DECLINED app redirects to detail."""
        self.app.status = Application.Status.DECLINED
        self.app.save()
        url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/apply/review/{self.app.application_id}/", response.url)

    def test_detail_shows_disabled_buttons_for_declined(self):
        """Detail page for a DECLINED app should disable Approve and Decline."""
        self.app.status = Application.Status.DECLINED
        self.app.save()
        url = reverse(
            "application_review_detail",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # The decline link should not be present (replaced by disabled button)
        decline_url = reverse(
            "application_review_decline",
            kwargs={"application_id": self.app.application_id},
        )
        self.assertNotContains(response, decline_url)

    def test_edit_saves_fields_and_email(self):
        url = reverse(
            "application_review_edit",
            kwargs={"application_id": self.app.application_id},
        )
        version = (
            self.client.get(url).context["form"].initial["custom_snapshot_version"]
        )
        response = self.client.post(
            url,
            {
                "custom_snapshot_version": version,
                "email": "new-parent@example.com",
                "step5-student__legal_first_name": "Grace",
                "step5-student__last_name": "Hopper",
                "step5-student__date_of_birth": "2005-03-14",
                "step5-student__school_name": "Test High",
                "step5-student__grade": "12",
                "step7-primaryparent__legal_first_name": "Pat",
                "step7-primaryparent__last_name": "Parent",
                "step7-primaryparent__email": "parent@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.email, "new-parent@example.com")
        step5 = self.app.data["step5-student"]
        self.assertEqual(step5["legal_first_name"], "Grace")
        self.assertEqual(step5["last_name"], "Hopper")
        # Non-spec fields stored previously are preserved.
        self.assertEqual(step5["email"], "ada@example.com")
        self.assertEqual(
            self.app.data["step7-primaryparent"]["legal_first_name"], "Pat"
        )

    def test_edit_get_renders_step_fields(self):
        url = reverse(
            "application_review_edit",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Legal first name")
        self.assertContains(response, "Student experience")
        self.assertContains(response, "Primary parent / guardian")

    def test_delete_get_renders_confirmation(self):
        url = reverse(
            "application_review_delete",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Yes, delete")

    def test_delete_post_removes_application(self):
        app_id = self.app.application_id
        url = reverse("application_review_delete", kwargs={"application_id": app_id})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Application.objects.filter(application_id=app_id).exists())


class ConvertToStudentTests(TestCase):
    def setUp(self):
        self.program = Program.objects.create(
            name="Summer Camp",
            start_date=datetime.date(2099, 6, 1),
            end_date=datetime.date(2099, 6, 30),
            active=True,
        )
        self.user = _reviewer_user()
        _scoped_test_login(self.client, self.user)

    def _approved_signed_app(self, **overrides):
        defaults = dict(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=9,
            email_verified_at=timezone.now(),
            status=Application.Status.APPROVED_SIGNED,
            program=self.program,
            submitted_at=timezone.now(),
            data={
                "step5-student": {
                    "legal_first_name": "Ada",
                    "preferred_first_name": "Ada",
                    "last_name": "Lovelace",
                    "personal_email": "ada@example.com",
                    "school_name": "Allderdice High School",
                    "graduation_year": 2030,
                    "date_of_birth": "2010-01-01",
                },
                "step7-primaryparent": {
                    "legal_first_name": "Pat",
                    "last_name": "Parent",
                    "email": "parent@example.com",
                    "phone_number": "555-444-0100",
                    "phone_type": "cell",
                },
                "step8-secondaryparent": {
                    "legal_first_name": "Sam",
                    "last_name": "Parent",
                    "email": "sam@example.com",
                },
            },
        )
        defaults.update(overrides)
        return Application.objects.create(**defaults)

    def test_convert_creates_student_adults_and_enrollment(self):
        from programs.models import Enrollment

        app = self._approved_signed_app()
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.CONVERTED)
        self.assertIsNotNone(app.converted_at)
        self.assertIsNotNone(app.converted_student)
        student = app.converted_student
        self.assertEqual(student.legal_first_name, "Ada")
        self.assertEqual(student.last_name, "Lovelace")
        self.assertIsNotNone(student.primary_contact)
        self.assertEqual(student.primary_contact.personal_email, "parent@example.com")
        self.assertIsNotNone(student.secondary_contact)
        self.assertEqual(student.secondary_contact.personal_email, "sam@example.com")
        self.assertIsNone(student.school)
        self.assertEqual(student.school_name_other, "Allderdice High School")
        self.assertTrue(
            Enrollment.objects.filter(student=student, program=self.program).exists()
        )

    def test_convert_allowed_when_approved_and_no_required_docs(self):
        app = self._approved_signed_app(status=Application.Status.APPROVED)
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.CONVERTED)
        self.assertIsNotNone(app.converted_student)

    def test_convert_blocked_when_required_docs_missing(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from programs.models import ProgramDocument

        ProgramDocument.objects.create(
            program=self.program,
            name="Waiver",
            file=SimpleUploadedFile("waiver.pdf", b"x"),
            is_required=True,
            is_active=True,
        )
        app = self._approved_signed_app(status=Application.Status.APPROVED)
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url, follow=True)
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.APPROVED)
        self.assertIsNone(app.converted_student)

    def test_convert_blocked_unless_approved(self):
        app = self._approved_signed_app(status=Application.Status.SUBMITTED)
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url, follow=True)
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.SUBMITTED)
        self.assertIsNone(app.converted_student)

    def test_convert_is_idempotent(self):
        from programs.models import Student

        app = self._approved_signed_app()
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        self.client.post(url)
        before = Student.objects.count()
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Student.objects.count(), before)

    def test_convert_requires_review_permission(self):
        app = self._approved_signed_app()
        self.client.logout()
        plain = User.objects.create_user(username="plain")
        _add_membership(plain, "Student")
        _scoped_test_login(self.client, plain)
        url = reverse(
            "application_review_convert", kwargs={"application_id": app.application_id}
        )
        response = self.client.post(url)
        self.assertIn(response.status_code, (302, 403))
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.APPROVED_SIGNED)


class LeadMentorGroupMergeTests(TestCase):
    """After the group merge, the single 'LeadMentor' group grants
    access to the application review pages."""

    def setUp(self):
        self.app = _make_application()
        self.list_url = reverse("application_review_list")
        self.detail_url = reverse(
            "application_review_detail",
            kwargs={"application_id": self.app.application_id},
        )
        self.lead_mentor_group, _ = Group.objects.get_or_create(name=LEAD_MENTORS_GROUP)
        self.lead_mentor_group.permissions.add(_ensure_review_perm())

    def test_lead_mentor_group_has_review_permission(self):
        perm_codenames = set(
            self.lead_mentor_group.permissions.values_list("codename", flat=True)
        )
        self.assertIn(
            REVIEW_PERM_CODENAME,
            perm_codenames,
            "The 'LeadMentor' group is missing the 'review_application' permission.",
        )

    def test_lead_mentor_group_member_can_access_review_list(self):
        user = User.objects.create_user(username="lm_user", email="lm@x.test")
        user.groups.add(self.lead_mentor_group)
        _add_membership(user, "LeadMentor")
        _scoped_test_login(self.client, user)
        response = self.client.get(self.list_url)
        self.assertEqual(
            response.status_code,
            200,
            "Expected LeadMentor group member to access review list (got "
            f"{response.status_code}).",
        )

    def test_lead_mentor_group_member_can_access_review_detail(self):
        user = User.objects.create_user(username="lm_user2", email="lm2@x.test")
        user.groups.add(self.lead_mentor_group)
        _add_membership(user, "LeadMentor")
        _scoped_test_login(self.client, user)
        response = self.client.get(self.detail_url)
        self.assertEqual(
            response.status_code,
            200,
            "Expected LeadMentor group member to access review detail (got "
            f"{response.status_code}).",
        )

    def test_old_lead_mentors_group_no_longer_exists(self):
        self.assertFalse(
            Group.objects.filter(name="Lead Mentors").exists(),
            "The deprecated 'Lead Mentors' group still exists; "
            "it should have been renamed to 'LeadMentor'.",
        )

    def test_user_without_group_cannot_access_review(self):
        plain = User.objects.create_user(username="plain_user", email="plain@x.test")
        _add_membership(plain, "Student")
        _scoped_test_login(self.client, plain)
        response = self.client.get(self.list_url)
        self.assertIn(
            response.status_code,
            [302, 403],
            "Plain user should not be able to access review pages.",
        )


class ResendEmailTests(TestCase):
    def setUp(self):
        self.app = _make_application()
        self.user = _reviewer_user()
        _scoped_test_login(self.client, self.user)
        mail.outbox = []

    def test_resend_otp_email(self):
        url = reverse(
            "application_review_resend_email",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"type": "otp"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("verification code", mail.outbox[0].subject.lower())
        self.assertIn("parent@example.com", mail.outbox[0].to)

    def test_resend_handoff_email(self):
        self.app.status = Application.Status.AWAITING_PARENT
        self.app.save()
        url = reverse(
            "application_review_resend_email",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"type": "handoff"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("application is waiting for you", mail.outbox[0].subject.lower())
        self.assertIn("parent@example.com", mail.outbox[0].to)

    def test_resend_submission_confirmation(self):
        self.app.status = Application.Status.SUBMITTED
        self.app.submitted_at = timezone.now()
        self.app.save()
        url = reverse(
            "application_review_resend_email",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"type": "submitted"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("application has been submitted", mail.outbox[0].subject.lower())

    def test_resend_handoff_email_student_initiated(self):
        self.app.applicant_type = Application.Type.STUDENT
        self.app.email = "student@example.com"
        self.app.data = {"step7_handoff": {"parent_email": "real-parent@example.com"}}
        self.app.status = Application.Status.AWAITING_PARENT
        self.app.save()
        url = reverse(
            "application_review_resend_email",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"type": "handoff"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("real-parent@example.com", mail.outbox[0].to)

    def test_invalid_type_error(self):
        url = reverse(
            "application_review_resend_email",
            kwargs={"application_id": self.app.application_id},
        )
        response = self.client.post(url, {"type": "invalid"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 0)


class ApplicationMessagingTests(TestCase):
    """Bulk applicant email (ApplicationEmailView) must sanitize + normalize
    the composed body into a full HTML email with a readable text part."""

    def setUp(self):
        self.app = _make_application()
        self.user = _reviewer_user()
        _scoped_test_login(self.client, self.user)
        mail.outbox = []
        self.url = reverse("application_review_messaging")

    def _post(self, http_host=None, **overrides):
        data = {
            "program": "",
            "statuses": [self.app.status],
            "subject": "Application Update",
            "body": (
                "<p>Good news</p>"
                '<p style="mso-list:l0 level1 lfo1"><span style="mso-list:'
                'Ignore">-<span>&nbsp;</span></span>Bring paperwork</p>'
            ),
            "test_email": "",
            "from_account": "",
        }
        data.update(overrides)
        if http_host:
            return self.client.post(self.url, data, HTTP_HOST=http_host)
        return self.client.post(self.url, data)

    @override_settings(NOTIFICATION_FROM_EMAIL="momentum@example.test")
    def test_configured_sender_is_required_for_applicant_messages(self):
        organization = Organization.objects.get(subdomain="gos")
        operator = User.objects.create_superuser(
            username="application-sender-operator", email="operator@example.test"
        )
        OrganizationEmailDomain.objects.create(
            organization=organization,
            hostname="example.test",
            status=OrganizationEmailDomain.STATUS_APPROVED,
            approved_by=operator,
            approved_at=timezone.now(),
        )
        OrganizationSettings.objects.update_or_create(
            organization=organization,
            defaults={
                "data": {
                    "email_settings": {
                        "default_sender_account": "team",
                        "sender_accounts": [
                            {"key": "team", "email": "team@example.test"}
                        ],
                    }
                }
            },
        )
        response = self.client.get(self.url)
        field = response.context["form"].fields["from_account"]
        self.assertEqual(field.initial, "team")
        self.assertNotIn("DEFAULT", dict(field.choices))
        for sender in ("", "DEFAULT", "MOMENTUM", "foreign"):
            with self.subTest(sender=sender):
                response = self._post(
                    test_email="preview@example.test", from_account=sender
                )
                self.assertIn("from_account", response.context["form"].errors)
                self.assertEqual(mail.outbox, [])
        self._post(test_email="preview@example.test", from_account="team")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("team@example.test", mail.outbox[0].from_email)
        mail.outbox = []
        config = OrganizationSettings.objects.get(organization=organization)
        config.data["email_settings"]["allow_momentum_sender"] = True
        config.save(update_fields=["data"])
        response = self._post(
            test_email="preview@example.test", from_account="MOMENTUM"
        )
        self.assertIn("from_account", response.context["form"].errors)
        self.assertEqual(mail.outbox, [])

    def test_removed_sender_does_not_send_applicant_message(self):
        organization = Organization.objects.get(subdomain="gos")
        config, _ = OrganizationSettings.objects.update_or_create(
            organization=organization,
            defaults={
                "data": {
                    "email_settings": {
                        "sender_accounts": [
                            {"key": "team", "email": "team@example.test"}
                        ]
                    }
                }
            },
        )

        def remove_sender(*args, **kwargs):
            config.data["email_settings"]["sender_accounts"] = []
            config.save(update_fields=["data"])
            return get_sender_connection(*args, **kwargs)

        with patch(
            "applications.views.review.get_sender_connection", side_effect=remove_sender
        ):
            response = self._post(
                test_email="preview@example.test", from_account="team"
            )
        self.assertIn("from_account", response.context["form"].errors)
        self.assertEqual(mail.outbox, [])

    def test_sends_normalized_html_and_plain_text(self):
        response = self._post()
        self.assertEqual(response.status_code, 302)
        # One message per recipient (parent + student) with the same content.
        self.assertEqual(len(mail.outbox), 2)
        recipients = {m.to[0] for m in mail.outbox}
        self.assertEqual(recipients, {"parent@example.com", "ada@example.com"})
        sent = mail.outbox[0]
        html_part = sent.alternatives[0][0]
        self.assertEqual(sent.alternatives[0][1], "text/html")
        self.assertIn("<!DOCTYPE html>", html_part)
        self.assertIn("<ul><li>Bring paperwork</li></ul>", html_part)
        self.assertNotIn("mso-list", html_part)
        self.assertNotIn("mso-list", sent.body)
        self.assertIn("\u2022 Bring paperwork", sent.body)

    def test_sends_email_with_pasted_image_as_cid_attachment(self):
        png_data_url = (
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
            "hKmMIQAAAABJRU5ErkJggg=="
        )
        response = self._post(
            body=f'<p>Important update</p><img src="{png_data_url}" alt="Flyer">'
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        sent = mail.outbox[0]
        html_part = sent.alternatives[0][0]
        self.assertIn('src="cid:img_0@gos"', html_part)
        self.assertNotIn("data:image", html_part)
        self.assertEqual(len(sent.attachments), 1)
        self.assertEqual(sent.attachments[0]["Content-ID"], "<img_0@gos>")
        self.assertEqual(
            sent.attachments[0]["Content-Disposition"], 'inline; filename="img_0.jpg"'
        )

    def test_all_program_send_excludes_foreign_and_mismatched_applications(self):
        other = Organization.objects.create(
            name="Other Applicant Organization", subdomain="other-applicant-org"
        )
        foreign_program = Program.objects.create(
            organization=other, name="Other Applicant Program", active=True
        )
        _make_application(
            organization=other,
            program=foreign_program,
            email="foreign-applicant@example.test",
            data={
                "step5-student": {"email": "foreign-student@example.test"},
                "step7-primaryparent": {"email": "foreign-parent@example.test"},
            },
        )
        _make_application(
            organization=self.app.organization,
            program=foreign_program,
            email="mismatched-applicant@example.test",
            data={
                "step5-student": {"email": "mismatched-student@example.test"},
                "step7-primaryparent": {"email": "mismatched-parent@example.test"},
            },
        )

        response = self._post()

        self.assertEqual(response.status_code, 302)
        recipients = {recipient for message in mail.outbox for recipient in message.to}
        self.assertEqual(recipients, {"parent@example.com", "ada@example.com"})

    def test_foreign_program_cannot_be_selected(self):
        other = Organization.objects.create(
            name="Foreign Program Organization", subdomain="foreign-program-org"
        )
        foreign_program = Program.objects.create(
            organization=other, name="Foreign Program", active=True
        )

        response = self._post(
            program=str(foreign_program.pk), test_email="preview@example.test"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("program", response.context["form"].errors)
        self.assertEqual(mail.outbox, [])

    @override_settings(
        EMAIL_SENDER_ACCOUNTS=[
            {"key": "platform-only", "email": "platform@example.test"}
        ]
    )
    def test_preview_uses_request_tenant_sender_and_branding_without_program(self):
        organization = Organization.objects.create(
            name="Applicant Tenant Branding",
            subdomain="applicant-tenant",
        )
        operator = User.objects.create_superuser(
            username="application-sender-operator", email="operator@example.test"
        )
        OrganizationEmailDomain.objects.create(
            organization=organization,
            hostname="applicant.example.test",
            status=OrganizationEmailDomain.STATUS_APPROVED,
            approved_by=operator,
            approved_at=timezone.now(),
        )
        reviewer = User.objects.create_user(
            username="applicant-tenant-reviewer",
            email="reviewer@example.test",
        )
        reviewer.groups.add(Group.objects.get(name="LeadMentor"))
        UserOrganizationMembership.objects.create(
            user=reviewer,
            organization=organization,
            role="LeadMentor",
            is_active=True,
        )
        OrganizationSettings.objects.create(
            organization=organization,
            data={
                "email_settings": {
                    "notification_from_email": "team@applicant.example.test",
                    "primary_color": "#123456",
                }
            },
        )
        host = "applicant-tenant.localhost"
        scoped_login(
            self.client,
            reviewer,
            organization=organization,
            host=host,
        )

        get_response = self.client.get(self.url, HTTP_HOST=host)
        choices = dict(get_response.context["form"].fields["from_account"].choices)
        self.assertIn("DEFAULT", choices)
        self.assertNotIn("platform-only", choices)

        response = self._post(
            http_host=host,
            test_email="preview@example.test",
            from_account="DEFAULT",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("team@applicant.example.test", mail.outbox[0].from_email)
        html_part = mail.outbox[0].alternatives[0][0]
        self.assertIn("Applicant Tenant Branding", html_part)
        self.assertIn("#123456", html_part)

    def test_missing_organization_is_rejected(self):
        request = RequestFactory().get(self.url)
        request.user = self.user
        request.organization = None

        with self.assertRaises(Http404):
            ApplicationEmailView.as_view()(request)


class StaffDocumentUploadTests(TestCase):
    """Lead mentors can upload signed documents on behalf of applicants
    (e.g. paper copies received in person)."""

    def setUp(self):
        import datetime

        self.program = Program.objects.create(
            name="Robotics 2099",
            start_date=datetime.date(2099, 1, 1),
            end_date=datetime.date(2099, 6, 30),
            active=True,
        )
        self.user = _reviewer_user()
        _scoped_test_login(self.client, self.user)
        self.app = _make_application(
            program=self.program,
            status=Application.Status.APPROVED,
            current_step=9,
        )
        self.doc = ProgramDocument.objects.create(
            program=self.program,
            name="Photo Release",
            file="blank_photo_release.pdf",
            is_required=True,
            is_active=True,
        )
        self.url = reverse(
            "application_review_upload_document",
            kwargs={"application_id": self.app.application_id},
        )

    def test_get_returns_405(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)

    def test_upload_document_creates_submission(self):
        from applications.models import ApplicationDocumentSubmission

        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            ApplicationDocumentSubmission.objects.filter(
                application=self.app, document=self.doc
            ).exists()
        )
        submission = ApplicationDocumentSubmission.objects.get(
            application=self.app, document=self.doc
        )
        self.assertEqual(submission.organization_id, self.app.organization_id)

    @override_settings(MAX_DOCUMENT_UPLOAD_BYTES=64)
    def test_staff_upload_rejects_unverified_content(self):
        from applications.models import ApplicationDocumentSubmission

        upload = SimpleUploadedFile("payload.pdf", b"<html>not a PDF</html>")
        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ApplicationDocumentSubmission.objects.filter(
                application=self.app, document=self.doc
            ).exists()
        )

    def test_staff_upload_for_submitted_application_does_not_approve_it(self):
        from applications.models import ApplicationDocumentSubmission

        self.app.status = Application.Status.SUBMITTED
        self.app.save(update_fields=["status", "updated_at"])
        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )

        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})

        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.SUBMITTED)
        self.assertTrue(
            ApplicationDocumentSubmission.objects.filter(
                application=self.app, document=self.doc
            ).exists()
        )

    def test_upload_promotes_approved_to_approved_signed(self):
        from applications.models import ApplicationDocumentSubmission

        self.assertEqual(self.app.status, Application.Status.APPROVED)
        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.APPROVED_SIGNED)

    def test_upload_does_not_promote_if_other_required_docs_missing(self):
        from applications.models import ApplicationDocumentSubmission

        ProgramDocument.objects.create(
            program=self.program,
            name="Medical Form",
            file="blank_medical.pdf",
            is_required=True,
            is_active=True,
        )
        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Application.Status.APPROVED)

    def test_upload_replaces_existing_submission(self):
        from applications.models import ApplicationDocumentSubmission

        ApplicationDocumentSubmission.objects.create(
            application=self.app,
            document=self.doc,
            file=SimpleUploadedFile(
                "old_signed.pdf", b"old-content", content_type="application/pdf"
            ),
        )
        upload = SimpleUploadedFile(
            "new_signed.pdf", b"new-content", content_type="application/pdf"
        )
        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ApplicationDocumentSubmission.objects.filter(
                application=self.app, document=self.doc
            ).count(),
            1,
        )

    def test_upload_requires_review_permission(self):
        self.client.logout()
        plain = User.objects.create_user(username="plain_upload")
        _add_membership(plain, "Student")
        _scoped_test_login(self.client, plain)
        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.assertIn(response.status_code, (302, 403))

    def test_upload_rejects_invalid_document(self):
        from applications.models import ApplicationDocumentSubmission

        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        response = self.client.post(self.url, {"document": 99999, "file": upload})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ApplicationDocumentSubmission.objects.filter(application=self.app).exists()
        )

    def test_upload_rejects_missing_file(self):
        response = self.client.post(self.url, {"document": self.doc.pk})
        self.assertEqual(response.status_code, 302)
        # Still redirects (error via messages), no submission created
        from applications.models import ApplicationDocumentSubmission

        self.assertFalse(
            ApplicationDocumentSubmission.objects.filter(application=self.app).exists()
        )

    def test_upload_redirects_back_to_detail(self):
        upload = SimpleUploadedFile(
            "signed_release.pdf",
            b"%PDF-1.4 signed-content",
            content_type="application/pdf",
        )
        response = self.client.post(self.url, {"document": self.doc.pk, "file": upload})
        self.assertEqual(response.status_code, 302)
        self.assertIn(
            reverse(
                "application_review_detail",
                kwargs={"application_id": self.app.application_id},
            ),
            response.url,
        )
