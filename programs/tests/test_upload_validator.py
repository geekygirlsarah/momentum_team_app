from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from programs.utils.uploads import validate_upload


class UploadValidationTests(SimpleTestCase):
    def test_allowed_pdf_png_and_jpeg_signatures_are_accepted(self):
        uploads = (
            ("signed.pdf", b"%PDF-1.7 valid signature", "application/pdf"),
            ("scan.png", b"\x89PNG\r\n\x1a\nimage data", "image/png"),
            ("scan.jpeg", b"\xff\xd8\xffimage data", "image/jpeg"),
        )

        for filename, content, mime_type in uploads:
            with self.subTest(filename=filename):
                validate_upload(
                    SimpleUploadedFile(filename, content),
                    allowed_types=(mime_type,),
                    max_bytes=1024,
                )

    def test_disallowed_extension_is_rejected(self):
        upload = SimpleUploadedFile("payload.svg", b"<svg></svg>")

        with self.assertRaises(ValidationError):
            validate_upload(
                upload,
                allowed_types=("application/pdf", "image/png", "image/jpeg"),
                max_bytes=1024,
            )

    def test_mismatched_magic_bytes_are_rejected(self):
        upload = SimpleUploadedFile("payload.pdf", b"<html><script>bad</script>")

        with self.assertRaises(ValidationError):
            validate_upload(
                upload,
                allowed_types=("application/pdf",),
                max_bytes=1024,
            )

    def test_oversized_file_is_rejected(self):
        upload = SimpleUploadedFile("large.pdf", b"%PDF-1.4 too large")

        with self.assertRaises(ValidationError):
            validate_upload(upload, allowed_types=("application/pdf",), max_bytes=8)
