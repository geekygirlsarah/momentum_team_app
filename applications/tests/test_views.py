"""End-to-end-ish tests for the application wizard views (Steps 1-4)."""

from __future__ import annotations

import datetime
import re

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from applications.models import (
    APP_ID_LENGTH,
    Application,
    OtpVerifyResult,
)
from applications.tests.access_helpers import verify_application_browser
from organizations.models import Organization
from programs.models import Program


class WizardFlowTests(TestCase):
    def setUp(self):
        today = timezone.localdate()
        self.future_program = Program.objects.create(
            name="Spring 2030",
            description="An upcoming program.",
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=120),
            active=True,
        )
        # UI lists future programs that are accepting applications. Ensure it's visible.
        # Use a valid date window (open now, close after the program ends).
        self.future_program.applications_open = today
        self.future_program.applications_close = today + datetime.timedelta(days=180)
        self.future_program.save(
            update_fields=["applications_open", "applications_close"]
        )
        self.current_program = Program.objects.create(
            name="Right Now",
            start_date=today - datetime.timedelta(days=10),
            end_date=today + datetime.timedelta(days=10),
            active=True,
        )
        # Ensure the "current" program is treated as closed for applications so it
        # appears under the current/closed section.
        self.current_program.applications_open = today - datetime.timedelta(days=30)
        self.current_program.applications_close = today - datetime.timedelta(days=1)
        self.current_program.save(
            update_fields=["applications_open", "applications_close"]
        )
        mail.outbox = []

    def start_application(self):
        response = self.client.post(reverse("apply_start"))
        self.assertEqual(response.status_code, 302)
        return Application.objects.get()

    def start_application_with_email(
        self, applicant_type="parent", email="parent@example.com"
    ):
        app = self.start_application()
        response = self.client.post(
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
            {"applicant_type": applicant_type, "email": email},
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        return app

    def verified_application(self, **kwargs):
        app = Application.objects.create(**kwargs)
        verify_application_browser(self.client, app)
        return app

    # --- Step 1 ---------------------------------------------------------

    def test_step1_get_renders_welcome(self):
        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        # Default site-settings welcome text is shown.
        self.assertContains(response, "Welcome")
        self.assertContains(response, "Application ID")

    def test_step1_explains_who_can_apply(self):
        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Students")
        self.assertContains(response, "Parent")
        self.assertContains(response, "Mentor")

    def test_step1_lists_upcoming_programs(self):
        self.future_program.description = "A great first robotics program."
        self.future_program.grade_range_start = 4
        self.future_program.grade_range_end = 6
        self.future_program.cost = "$300"
        self.future_program.save()

        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        # Name, grade range, and dates are visible without expanding.
        self.assertContains(response, self.future_program.name)
        self.assertContains(response, "4th")
        self.assertContains(response, "6th")
        self.assertContains(response, "Runs")
        # The full details (description, cost) are inside the expandable area.
        self.assertContains(response, "collapse")
        self.assertContains(response, "A great first robotics program.")
        self.assertContains(response, "$300")
        # Closed programs are not shown here.
        self.assertNotContains(response, self.current_program.name)

    def test_step1_shows_application_deadline(self):
        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        expected = date_format(self.future_program.applications_close, "F j, Y")
        self.assertContains(response, f"Applications close on {expected}")

    def test_step1_hides_deadline_when_close_date_unset(self):
        # Program.save() backfills applications_close from end_date, so an
        # end date not set must accompany the null close date.
        self.future_program.applications_close = None
        self.future_program.end_date = None
        self.future_program.save()
        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Applications close on")

    def test_step1_shows_details_button_without_description_or_cost(self):
        # Programs with no description/cost on file must still offer a
        # "More details" button so the affordance is always visible.
        response = self.client.get(reverse("apply_start"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "More details")
        self.assertContains(response, "collapse")

    def test_step1_post_starts_new_application_and_redirects_to_step2(self):
        response = self.client.post(reverse("apply_start"))
        self.assertEqual(response.status_code, 302)
        app = Application.objects.get()
        self.assertEqual(len(app.application_id), APP_ID_LENGTH)
        self.assertEqual(
            response["Location"],
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
        )

    def test_step1_resume_with_unknown_id_shows_error(self):
        response = self.client.post(
            reverse("apply_resume"), {"application_id": "ZZZZZZZZ"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "couldn&#x27;t find")

    def test_step1_resume_with_known_id_redirects_to_current_step(self):
        # current_step=3 means email verify is next (step 3 in the URL)
        app = Application.objects.create(current_step=3)
        response = self.client.post(
            reverse("apply_resume"),
            {"application_id": app.application_id},
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_resume_link_view_redirects_to_current_step(self):
        app = Application.objects.create(current_step=2)
        response = self.client.get(
            reverse("apply_resume_link", kwargs={"application_id": app.application_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    # --- Step 2 ---------------------------------------------------------

    def test_step2_parent_requires_email(self):
        app = self.start_application()
        response = self.client.post(
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
            {"applicant_type": "parent", "email": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "An email address is required")

    def test_step2_student_with_email_advances(self):
        app = self.start_application()
        response = self.client.post(
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
            {"applicant_type": "student", "email": "kid@example.com"},
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(app.email, "kid@example.com")
        self.assertEqual(app.applicant_type, "student")
        self.assertGreaterEqual(app.current_step, 3)
        # The verification code is issued and emailed right when the email is
        # saved on Step 2, so a later reload can't silently replace it.
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(app.otp_hash)

    def test_step2_student_without_email_redirects_to_start_with_message(self):
        app = self.start_application()
        response = self.client.post(
            reverse("apply_step2", kwargs={"application_id": app.application_id}),
            {"applicant_type": "student", "email": ""},
        )
        self.assertRedirects(
            response, reverse("apply_start"), fetch_redirect_response=False
        )

    # --- Step 4 (Program Select) -----------------------------------------

    def test_step4_lists_future_and_current_programs_separately(self):
        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        response = self.client.get(
            reverse("apply_step4", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.future_program.name)
        self.assertContains(response, self.current_program.name)
        self.assertContains(response, "Applications for these programs are closed")

    def test_step4_shows_accordion_for_program_details(self):
        # Ensure the future program has a description (blurb)
        self.future_program.description = "This is a detailed blurb about the program."
        self.future_program.save()

        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        response = self.client.get(
            reverse("apply_step4", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        # Contains an accordion/collapse control to reveal details
        self.assertContains(response, 'data-bs-toggle="collapse"')
        # Expect an accordion container for grouping
        self.assertContains(response, "accordion")
        # The description should be present within the HTML (likely inside the collapsed area)
        self.assertContains(response, "This is a detailed blurb about the program.")

    def test_step4_post_only_accepts_future_programs(self):
        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        # Trying to pick a current (closed) program must fail validation.
        response = self.client.post(
            reverse("apply_step4", kwargs={"application_id": app.application_id}),
            {"program": self.current_program.pk},
        )
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertIsNone(app.program)

    def test_step4_post_with_future_program_advances(self):
        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        previous_progress = app.applicant_progress_at
        response = self.client.post(
            reverse("apply_step4", kwargs={"application_id": app.application_id}),
            {"program": self.future_program.pk},
        )
        self.assertRedirects(
            response,
            reverse("apply_continue", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(app.program_id, self.future_program.pk)
        self.assertGreater(app.applicant_progress_at, previous_progress)

    def test_step4_displays_grade_range(self):
        self.future_program.grade_range_start = 4
        self.future_program.grade_range_end = 6
        self.future_program.save()

        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        response = self.client.get(
            reverse("apply_step4", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        # UI updated: grade range is shown in a badge and may use an en-dash or hyphen
        html = response.content.decode()
        self.assertIn("badge", html)
        self.assertIn("4th", html)
        self.assertIn("6th", html)
        self.assertIn("Grade", html)

    def test_step4_shows_application_deadline(self):
        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            current_step=4,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        response = self.client.get(
            reverse("apply_step4", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        expected = date_format(self.future_program.applications_close, "F j, Y")
        self.assertContains(response, f"Applications close on {expected}")

    # --- Step 3 (Email Verify) -------------------------------------------

    def test_step3_get_issues_otp_and_emails_it(self):
        app = self.start_application_with_email()
        response = self.client.get(
            reverse("apply_step3", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertTrue(app.otp_hash)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("verification code", mail.outbox[0].subject.lower())
        # The email body contains the plain code and resume link.
        body = mail.outbox[0].body
        self.assertIn("Thanks for starting an application", body)
        self.assertIn(app.application_id, body)
        self.assertIn("Resume link:", body)
        # Extract the 6-digit code from the email body for use in next step.
        m = re.search(r"\b(\d{6})\b", body)
        self.assertIsNotNone(m)

    def test_step3_post_with_correct_code_advances_to_step4(self):
        app = self.start_application_with_email()
        match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(match)
        code = match.group(1)
        response = self.client.post(
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            {"code": code},
        )
        self.assertRedirects(
            response,
            reverse("apply_step4", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertIsNotNone(app.email_verified_at)
        self.assertEqual(app.status, Application.Status.EMAIL_VERIFIED)

    def test_step3_post_with_wrong_code_stays_on_page(self):
        app = self.start_application_with_email()
        response = self.client.post(
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            {"code": "000000"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "didn&#x27;t match")

    def test_step3_resend_issues_new_code(self):
        app = self.start_application_with_email()
        match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(match)
        old_code = match.group(1)
        old_hash = Application.objects.get(pk=app.pk).otp_hash
        mail.outbox = []
        response = self.client.post(
            reverse("apply_step3_resend", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertNotEqual(app.otp_hash, old_hash)
        # Old code should no longer verify.
        self.assertIsNot(app.verify_otp(old_code), OtpVerifyResult.SUCCESS)
        self.assertEqual(len(mail.outbox), 1)

    # --- Continue placeholder ------------------------------------------

    def test_continue_requires_verified_email(self):
        app = self.start_application()
        app.applicant_type = Application.Type.PARENT
        app.email = "parent@example.com"
        app.program = self.future_program
        app.current_step = 5
        app.save(update_fields=["applicant_type", "email", "program", "current_step"])
        response = self.client.get(
            reverse("apply_continue", kwargs={"application_id": app.application_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step4", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_continue_redirects_to_current_step_when_verified(self):
        app = self.verified_application(
            applicant_type="parent",
            email="parent@example.com",
            program=self.future_program,
            current_step=5,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        response = self.client.get(
            reverse("apply_continue", kwargs={"application_id": app.application_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step5", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )


class WelcomePageTests(TestCase):
    def test_step1_shows_welcome_message(self):
        response = self.client.get(reverse("apply_start"))
        self.assertContains(
            response,
            f"Welcome to the {Organization.objects.get(subdomain='gos').name} application system!",
        )
        self.assertContains(response, "Start a new application")
        self.assertContains(response, "Resume an application")
