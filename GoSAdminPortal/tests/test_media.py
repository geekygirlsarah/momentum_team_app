from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from GoSAdminPortal.media import serve_public_media


class PublicMediaProtectionTests(SimpleTestCase):
    sensitive_prefixes = (
        "agreement_submissions/",
        "application_documents/",
        "digital_signouts/",
        "guest_form_submissions/",
        "photos/adults/",
        "photos/mentors/",
        "photos/students/",
        "private/",
        "signed/",
        "student_documents/",
        "tax_forms/",
    )

    def test_sensitive_upload_prefixes_and_path_variants_are_not_served(self):
        request = RequestFactory().get("/media/")
        with patch("GoSAdminPortal.media.serve") as serve:
            for prefix in self.sensitive_prefixes:
                encoded_prefix = f"%{ord(prefix[0]):02x}{prefix[1:]}"
                paths = (
                    prefix + "record.pdf",
                    "public/../" + prefix + "record.pdf",
                    prefix.replace("/", "\\") + "record.pdf",
                    prefix.upper() + "record.pdf",
                    "public/%2e%2e/" + encoded_prefix + "record.pdf",
                )
                for path in paths:
                    with self.subTest(prefix=prefix, path=path):
                        response = serve_public_media(request, path)
                        self.assertEqual(response.status_code, 404)

        serve.assert_not_called()
