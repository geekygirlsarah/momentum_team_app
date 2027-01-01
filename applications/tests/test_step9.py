"""Tests for required documents before approval and legacy approved records."""

from __future__ import annotations

import datetime
import logging
import secrets
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.models import Application, ApplicationDocumentSubmission
from applications.services import (
    send_application_approved_email,
    send_application_documents_required_email,
)
from applications.tests.access_helpers import (
    grant_applicant_document_access,
    verify_application_browser,
)
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Program, ProgramDocument

# Use an isolated MEDIA_ROOT so file uploads from tests don't pollute the
# real media tree.
_TMP_MEDIA = tempfile.mkdtemp(prefix="gos-step9-media-")


def _approved_application(program, **overrides):
    defaults = dict(
        organization=program.organization,
        applicant_type=Application.Type.PARENT,
        email="parent@example.com",
        program=program,
        current_step=10,
        email_verified_at=timezone.now(),
        status=Application.Status.APPROVED,
        submitted_at=timezone.now(),
        data={
            "step5-student": {"legal_first_name": "Ada", "last_name": "Lovelace"},
            "step7-primaryparent": {
                "legal_first_name": "Pat",
                "last_name": "Parent",
                "email": "parent@example.com",
            },
            "step8-secondaryparent": {
                "legal_first_name": "Sam",
                "last_name": "Spouse",
                "relationship_to_student": "guardian",
            },
        },
    )
    defaults.update(overrides)
    return Application.objects.create(**defaults)


def _make_blank_pdf(name="form.pdf"):
    return SimpleUploadedFile(
        name=name, content=b"%PDF-1.4 blank", content_type="application/pdf"
    )


def _make_signed_upload(name="signed.pdf", content=b"%PDF-1.4 signed content"):
    return SimpleUploadedFile(
        name=name, content=content, content_type="application/pdf"
    )


@override_settings(
    MEDIA_ROOT=_TMP_MEDIA,
)
class Step9DocumentsTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_TMP_MEDIA, ignore_errors=True)

    def setUp(self):
        today = timezone.localdate()
        self.organization = Organization.objects.create(
            name="Document Tests",
            subdomain="document-tests",
        )
        self.program = Program.objects.create(
            name="Summer 2030",
            organization=self.organization,
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=120),
            active=True,
        )
        self.client.defaults["HTTP_HOST"] = "document-tests.localhost"
        self.doc_required = ProgramDocument.objects.create(
            program=self.program,
            name="Photo release form",
            description="Sign and return.",
            file=_make_blank_pdf("photo_release.pdf"),
            is_required=True,
            display_order=1,
        )
        self.doc_optional = ProgramDocument.objects.create(
            program=self.program,
            name="Optional handbook ack",
            file=_make_blank_pdf("handbook.pdf"),
            is_required=False,
            display_order=2,
        )
        mail.outbox = []

    def authorize_document_access(self, application):
        grant_applicant_document_access(self.client, application)

    # -- Access gating ------------------------------------------------------

    def test_submitted_application_requires_document_otp(self):
        app = _approved_application(
            self.program,
            status=Application.Status.SUBMITTED,
            current_step=10,
        )
        url = reverse("apply_step10", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse(
                "apply_step10_document_access",
                kwargs={"application_id": app.application_id},
            ),
        )

    def test_submitted_application_can_view_documents_after_document_verification(self):
        app = _approved_application(
            self.program,
            status=Application.Status.SUBMITTED,
            current_step=10,
        )
        self.authorize_document_access(app)

        response = self.client.get(
            reverse("apply_step10", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Photo release form")
        self.assertContains(response, "Optional handbook ack")

    def test_document_request_is_sent_to_parent_with_protected_access_link(self):
        app = _approved_application(
            self.program,
            applicant_type=Application.Type.STUDENT,
            email="student@example.com",
            status=Application.Status.SUBMITTED,
        )

        send_application_documents_required_email(app)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["parent@example.com"])
        self.assertNotIn("student@example.com", mail.outbox[0].to)
        self.assertIn("Photo release form", mail.outbox[0].body)
        self.assertIn(
            reverse(
                "apply_step10_document_access",
                kwargs={"application_id": app.application_id},
            ),
            mail.outbox[0].body,
        )

    def test_final_submission_sends_required_document_notice(self):
        app = _approved_application(
            self.program,
            current_step=9,
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5-student": {
                    "legal_first_name": "Ada",
                    "last_name": "Lovelace",
                    "email": "student@example.com",
                },
                "step6-experience": {},
                "step7-primaryparent": {
                    "legal_first_name": "Pat",
                    "last_name": "Parent",
                    "email": "parent@example.com",
                    "email_updates": True,
                },
            },
        )
        self.client.defaults["HTTP_HOST"] = f"{app.organization.subdomain}.localhost"
        verify_application_browser(self.client, app)

        response = self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {"confirm": "on"},
        )

        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.SUBMITTED)
        document_notices = [
            message
            for message in mail.outbox
            if message.subject.startswith("Action needed: required forms")
        ]
        self.assertEqual(len(document_notices), 1)
        self.assertEqual(document_notices[0].to, ["parent@example.com"])

    def test_approved_application_can_view_documents(self):
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        response = self.client.get(
            reverse("apply_step10", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Photo release form")
        self.assertContains(response, "Optional handbook ack")
        # Required badge shown for required doc.
        self.assertContains(response, "Required")

    def test_documents_page_resolves_warnings_without_debug_log(self):
        """Regression: _wizard_base.html renders ``{% if warnings %}`` on every
        wizard page, but only the Step 5 view supplied ``warnings`` in its
        context. Rendering Step 10 made Django's template engine fail the
        lookup and log ``VariableDoesNotExist`` at DEBUG on every request.

        ``warnings`` must resolve (falsily) on every wizard page so the base
        template renders without lookup failures.
        """
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        url = reverse("apply_step10", kwargs={"application_id": app.application_id})

        logger = logging.getLogger("django.template")
        seen = []

        def _capture(record):
            seen.append(record.getMessage())

        handler = logging.Handler()
        handler.emit = _capture
        original_level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)
        try:
            response = self.client.get(url)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(original_level)

        self.assertEqual(response.status_code, 200)
        self.assertIn("warnings", response.context)
        self.assertFalse(
            any("warnings" in message for message in seen),
            "Step 10 render logged a failed template lookup for 'warnings': " f"{seen}",
        )

    # -- Upload behavior ----------------------------------------------------

    def test_upload_creates_submission(self):
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        response = self.client.post(
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            {
                "document_id": self.doc_required.pk,
                "file": _make_signed_upload("photo_release_signed.pdf"),
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        subs = ApplicationDocumentSubmission.objects.filter(application=app)
        self.assertEqual(subs.count(), 1)
        sub = subs.get()
        self.assertEqual(sub.document_id, self.doc_required.pk)
        self.assertTrue(sub.file.name.endswith(".pdf"))

    def test_submitted_upload_does_not_approve_application(self):
        app = _approved_application(
            self.program,
            status=Application.Status.SUBMITTED,
            current_step=10,
        )
        self.authorize_document_access(app)

        response = self.client.post(
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            {
                "document_id": self.doc_required.pk,
                "file": _make_signed_upload("preapproval_release.pdf"),
            },
        )

        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.SUBMITTED)
        self.assertIsNone(app.reviewed_at)
        self.assertTrue(
            ApplicationDocumentSubmission.objects.filter(
                application=app, document=self.doc_required
            ).exists()
        )
        self.assertEqual(mail.outbox, [])

        reviewer = get_user_model().objects.create_user(
            username="document-reviewer",
            email="reviewer@example.test",
            password=secrets.token_urlsafe(32),
        )
        UserOrganizationMembership.objects.create(
            user=reviewer,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        reviewer_group, _ = Group.objects.get_or_create(name="LeadMentor")
        reviewer_group.permissions.add(
            Permission.objects.get(
                codename="review_application",
                content_type__app_label="applications",
            )
        )
        reviewer.groups.add(reviewer_group)
        scoped_login(
            self.client,
            reviewer,
            organization=self.organization,
            host="document-tests.localhost",
        )
        approval_response = self.client.post(
            reverse(
                "application_review_approve",
                kwargs={"application_id": app.application_id},
            )
        )
        self.assertEqual(approval_response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.APPROVED_SIGNED)
        self.assertIsNotNone(app.reviewed_at)
        self.assertEqual(app.reviewed_by, reviewer)
        self.assertEqual(len(mail.outbox), 1)

    def test_reupload_replaces_existing_submission(self):
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        url = reverse("apply_step10", kwargs={"application_id": app.application_id})
        self.client.post(
            url,
            {
                "document_id": self.doc_required.pk,
                "file": _make_signed_upload("first.pdf", b"%PDF-1.4 first"),
            },
        )
        self.client.post(
            url,
            {
                "document_id": self.doc_required.pk,
                "file": _make_signed_upload("second.pdf", b"%PDF-1.4 second"),
            },
        )
        # Still exactly one submission row for that (application, document).
        subs = ApplicationDocumentSubmission.objects.filter(
            application=app, document=self.doc_required
        )
        self.assertEqual(subs.count(), 1)

    def test_upload_with_unknown_document_id_is_rejected(self):
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        # An ID that doesn't belong to this program's docs:
        other_program = Program.objects.create(
            name="Other",
            start_date=timezone.localdate() + datetime.timedelta(days=30),
            end_date=timezone.localdate() + datetime.timedelta(days=90),
            active=True,
        )
        foreign_doc = ProgramDocument.objects.create(
            program=other_program,
            name="Foreign doc",
            file=_make_blank_pdf("foreign.pdf"),
        )
        response = self.client.post(
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            {
                "document_id": foreign_doc.pk,
                "file": _make_signed_upload(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ApplicationDocumentSubmission.objects.filter(application=app).count(),
            0,
        )

    def test_upload_with_missing_file_re_renders_form(self):
        app = _approved_application(self.program)
        self.authorize_document_access(app)
        response = self.client.post(
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            {"document_id": self.doc_required.pk},
        )
        # Form invalid → re-render page (200), no submission row created.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            ApplicationDocumentSubmission.objects.filter(application=app).count(),
            0,
        )

    # -- Routing for APPROVED applicants ------------------------------------

    def test_resume_link_for_approved_application_goes_to_step10(self):
        app = _approved_application(self.program)
        response = self.client.get(
            reverse("apply_resume_link", kwargs={"application_id": app.application_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_submitted_view_redirects_approved_application_to_step10(self):
        app = _approved_application(self.program)
        response = self.client.get(
            reverse("apply_submitted", kwargs={"application_id": app.application_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step10", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    # -- Approval email -----------------------------------------------------

    def test_send_application_approved_email_includes_parent_and_link(self):
        app = _approved_application(self.program)
        send_application_approved_email(app)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertIn("parent@example.com", msg.to)
        # Body should reference the application ID and the resume link
        # (which routes to /step10/ for APPROVED apps).
        self.assertIn(app.application_id, msg.body)
        self.assertIn("/apply/r/", msg.body)

    def test_student_handoff_document_notice_goes_only_to_handoff_parent(self):
        app = _approved_application(
            self.program,
            applicant_type=Application.Type.STUDENT,
            email="student@example.test",
            data={
                "step7_handoff": {"parent_email": "parent@example.test"},
                "step7-primaryparent": {"email": "other@example.test"},
            },
        )
        send_application_approved_email(app)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["parent@example.test"])
