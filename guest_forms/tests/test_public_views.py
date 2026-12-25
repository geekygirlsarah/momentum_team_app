"""Tests for the public guest form submission views (email confirmation)."""

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from guest_forms.models import GuestForm, GuestFormSubmission


class GuestFormSubmissionEmailTests(TestCase):
    """Regression: submitting a guest form must email the submitter a confirmation."""

    @classmethod
    def setUpTestData(cls):
        cls.guest_form = GuestForm.objects.create(
            name="Photo Release",
            slug="adult-waiver",
            file=SimpleUploadedFile(
                "form.pdf", b"%PDF-1.4 fake pdf", content_type="application/pdf"
            ),
        )

    def _pdf(self):
        return SimpleUploadedFile(
            "signed.pdf", b"%PDF-1.4 fake pdf", content_type="application/pdf"
        )

    def _valid_post_data(self):
        return {
            "participant_type": "student",
            "participant_first_name": "Alex",
            "participant_last_name": "Smith",
            "email": "alex@example.com",
            "phone_number": "4125551234",
            "phone_type": "cell",
            "team_number": "3504",
            "emergency_contact_name": "Jamie Smith",
            "emergency_contact_phone": "4125550000",
            "emergency_contact_relationship": "parent_guardian",
            "emergency_contact_other": "",
            "agreed_legal_notices": "on",
            "agreed_safety_guidelines": "on",
            "file": self._pdf(),
        }

    def test_submission_sends_confirmation_email(self):
        resp = self.client.post(
            reverse("guest_form_detail", args=[self.guest_form.slug]),
            self._valid_post_data(),
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp.url, reverse("guest_form_submitted", args=[self.guest_form.slug])
        )
        self.assertTrue(
            GuestFormSubmission.objects.filter(
                guest_form=self.guest_form, email="alex@example.com"
            ).exists()
        )

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["alex@example.com"])
        self.assertIn("Photo Release", email.subject)
        self.assertIn("Alex Smith", email.body)
        self.assertIn("Photo Release", email.body)

    def test_submission_stores_participant_type(self):
        resp = self.client.post(
            reverse("guest_form_detail", args=[self.guest_form.slug]),
            self._valid_post_data(),
        )
        self.assertEqual(resp.status_code, 302)
        submission = GuestFormSubmission.objects.get(
            guest_form=self.guest_form, email="alex@example.com"
        )
        self.assertEqual(submission.participant_type, "student")

    def test_submission_requires_participant_type(self):
        data = self._valid_post_data()
        del data["participant_type"]
        resp = self.client.post(
            reverse("guest_form_detail", args=[self.guest_form.slug]), data
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(GuestFormSubmission.objects.exists())

    def test_detail_page_renders_participant_type_choice(self):
        resp = self.client.get(
            reverse("guest_form_detail", args=[self.guest_form.slug])
        )
        self.assertContains(resp, 'name="participant_type"')

    def test_safety_guidelines_url_is_escaped_in_the_form_label(self):
        self.guest_form.safety_guidelines_url = (
            'https://example.test/"><img src=x onerror=alert(1)>'
        )
        self.guest_form.save(update_fields=["safety_guidelines_url"])

        response = self.client.get(
            reverse("guest_form_detail", args=[self.guest_form.slug])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<img src=x onerror=")
        self.assertContains(response, "&lt;img")
        self.assertContains(response, 'rel="noopener"')

    def test_invalid_submission_sends_no_email(self):
        data = self._valid_post_data()
        data["agreed_legal_notices"] = ""
        resp = self.client.post(
            reverse("guest_form_detail", args=[self.guest_form.slug]), data
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(MAX_DOCUMENT_UPLOAD_BYTES=64)
    def test_guest_submission_rejects_bad_signatures_extensions_and_oversize(self):
        invalid_uploads = (
            SimpleUploadedFile("payload.svg", b"<svg onload='alert(1)'></svg>"),
            SimpleUploadedFile("payload.pdf", b"<html>not a PDF</html>"),
            SimpleUploadedFile("large.pdf", b"%PDF-1.4 " + b"x" * 80),
        )
        url = reverse("guest_form_detail", args=[self.guest_form.slug])

        for upload in invalid_uploads:
            with self.subTest(filename=upload.name):
                response = self.client.post(
                    url,
                    {**self._valid_post_data(), "file": upload},
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(GuestFormSubmission.objects.exists())

        self.assertEqual(len(mail.outbox), 0)

    @override_settings(
        DEBUG=False,
        TESTING=True,
        GUEST_FORM_RATE_LIMIT_ENABLED=True,
        GUEST_FORM_IP_LIMIT=20,
        GUEST_FORM_EMAIL_LIMIT=2,
        GUEST_FORM_RATE_LIMIT_WINDOW_SECONDS=3600,
    )
    def test_guest_form_submission_is_limited_per_email(self):
        url = reverse("guest_form_detail", args=[self.guest_form.slug])
        headers = {"HTTP_CF_CONNECTING_IP": "203.0.113.18"}

        for _ in range(2):
            response = self.client.post(url, self._valid_post_data(), **headers)
            self.assertEqual(response.status_code, 302)

        response = self.client.post(url, self._valid_post_data(), **headers)

        self.assertEqual(response.status_code, 429)
        self.assertTrue(response["Retry-After"])
        self.assertEqual(
            GuestFormSubmission.objects.filter(email="alex@example.com").count(), 2
        )
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(
        DEBUG=False,
        TESTING=True,
        GUEST_FORM_RATE_LIMIT_ENABLED=True,
        GUEST_FORM_IP_LIMIT=2,
        GUEST_FORM_EMAIL_LIMIT=20,
        GUEST_FORM_RATE_LIMIT_WINDOW_SECONDS=3600,
    )
    def test_guest_form_submission_is_limited_per_client_ip(self):
        url = reverse("guest_form_detail", args=[self.guest_form.slug])
        headers = {
            "HTTP_CF_CONNECTING_IP": "203.0.113.18",
            "HTTP_X_FORWARDED_FOR": "198.51.100.1",
        }

        for index in range(2):
            data = self._valid_post_data()
            data["email"] = f"alex{index}@example.com"
            response = self.client.post(url, data, **headers)
            self.assertEqual(response.status_code, 302)

        response = self.client.post(
            url,
            {**self._valid_post_data(), "email": "another@example.com"},
            HTTP_CF_CONNECTING_IP="203.0.113.18",
            HTTP_X_FORWARDED_FOR="198.51.100.99",
        )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(GuestFormSubmission.objects.count(), 2)

    @override_settings(DEBUG=False, TESTING=True)
    def test_submission_ip_uses_cloudflare_header_not_forwarded_for(self):
        self.client.post(
            reverse("guest_form_detail", args=[self.guest_form.slug]),
            self._valid_post_data(),
            HTTP_CF_CONNECTING_IP="203.0.113.18",
            HTTP_X_FORWARDED_FOR="198.51.100.99",
        )

        submission = GuestFormSubmission.objects.get(email="alex@example.com")
        self.assertEqual(submission.submitted_ip, "203.0.113.18")
