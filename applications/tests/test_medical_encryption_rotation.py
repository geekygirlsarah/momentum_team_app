import base64
from io import StringIO

from cryptography.fernet import Fernet
from django.core.management import call_command, get_commands
from django.db import connection
from django.test import TestCase, override_settings

from applications.models import Application
from programs.models import Program, School, Student

CURRENT_KEY = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="
TEST_SECRET = "test-secret-key-for-legacy-encryption!!"  # nosec B105


def _legacy_fernet(secret_key=TEST_SECRET):
    """Build a Fernet instance using the old SECRET_KEY-derived algorithm."""
    key = base64.urlsafe_b64encode(secret_key[:32].encode().ljust(32, b"\0"))
    return Fernet(key)


def _write_encrypted(student, plaintext_fields, fernet_instance):
    """Write ciphertext produced by *fernet_instance* directly to the DB
    via raw SQL (bypassing the model layer entirely)."""
    set_clauses = []
    params = []
    for field_name, plaintext in plaintext_fields.items():
        set_clauses.append(f"{field_name} = %s")
        params.append(fernet_instance.encrypt(plaintext.encode()).decode())
    params.append(student.pk)

    sql = "UPDATE programs_student "
    sql += f"SET {', '.join(set_clauses)} WHERE id = %s"
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
    student.refresh_from_db()


@override_settings(FILE_ENCRYPTION_KEY=CURRENT_KEY, SECRET_KEY=TEST_SECRET)
class MedicalEncryptionRotationTests(TestCase):
    """Medical data safety during the general key rotation command."""

    def setUp(self):
        school = School.objects.create(name="Test High")
        self.program = Program.objects.create(
            name="Robotics",
            start_date="2026-01-01",
            end_date="2026-06-01",
            active=True,
        )
        self.student = Student.objects.create(
            legal_first_name="Ada",
            last_name="Lovelace",
            date_of_birth="2010-01-01",
            school=school,
            graduation_year=2028,
        )
        self.app = Application.objects.create(
            applicant_type=Application.Type.STUDENT,
            email="ada@example.com",
            program=self.program,
            status=Application.Status.CONVERTED,
            converted_student=self.student,
            data={
                "step5-student": {
                    "allergies": "Peanuts",
                    "dietary_restrictions": "Vegetarian",
                    "medical_notes": "Asthma inhaler needed",
                },
            },
        )

    def assert_unrecoverable_failure_summary(self, output, student, fields):
        output_text = output.getvalue()
        for field in fields:
            self.assertIn(
                f"Could not decrypt Student#{student.pk} field {field}", output_text
            )
        reported_count = int(
            output_text.rsplit("Failed (unrecoverable): ", 1)[1].splitlines()[0]
        )
        self.assertEqual(reported_count, output_text.count("Could not decrypt "))

    # -- basic behaviour ---------------------------------------------------

    def test_legacy_ciphertext_is_not_replaced_by_application_data(self):
        legacy = _legacy_fernet()
        _write_encrypted(
            self.student,
            {
                "allergies": "Peanuts",
                "dietary_restrictions": "Vegetarian",
                "medical_notes": "Asthma inhaler needed",
            },
            legacy,
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.student.refresh_from_db()
        self.assertEqual(
            legacy.decrypt(self.student.allergies.encode()).decode(), "Peanuts"
        )
        self.assertEqual(
            legacy.decrypt(self.student.dietary_restrictions.encode()).decode(),
            "Vegetarian",
        )
        self.assertEqual(
            legacy.decrypt(self.student.medical_notes.encode()).decode(),
            "Asthma inhaler needed",
        )
        self.assert_unrecoverable_failure_summary(
            out,
            self.student,
            ["allergies", "dietary_restrictions", "medical_notes"],
        )

    def test_unknown_key_fields_are_not_replaced_by_app_data(self):
        unknown_key = Fernet.generate_key()
        _write_encrypted(
            self.student,
            {
                "allergies": "Peanuts",
                "dietary_restrictions": "Vegetarian",
                "medical_notes": "Asthma inhaler needed",
            },
            Fernet(unknown_key),
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.student.refresh_from_db()
        self.assertEqual(
            Fernet(unknown_key).decrypt(self.student.allergies.encode()).decode(),
            "Peanuts",
        )
        self.assertEqual(
            Fernet(unknown_key)
            .decrypt(self.student.dietary_restrictions.encode())
            .decode(),
            "Vegetarian",
        )
        self.assertEqual(
            Fernet(unknown_key).decrypt(self.student.medical_notes.encode()).decode(),
            "Asthma inhaler needed",
        )
        self.assert_unrecoverable_failure_summary(
            out,
            self.student,
            ["allergies", "dietary_restrictions", "medical_notes"],
        )

    def test_already_correct_fields_are_skipped(self):
        """Fields correctly encrypted with the current key should be skipped."""
        self.student.allergies = "Peanuts"
        self.student.dietary_restrictions = "Vegetarian"
        self.student.medical_notes = "Asthma inhaler needed"
        self.student.save()
        self.student.refresh_from_db()

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.student.refresh_from_db()
        self.assertEqual(self.student.allergies, "Peanuts")
        self.assertEqual(self.student.dietary_restrictions, "Vegetarian")
        self.assertEqual(self.student.medical_notes, "Asthma inhaler needed")
        self.assertIn("Updated: 0", out.getvalue())

    def test_current_value_is_not_replaced_by_older_application_data(self):
        self.student.allergies = "Updated allergy"
        self.student.save()

        call_command("reencrypt_encrypted_data", stdout=StringIO())

        self.student.refresh_from_db()
        self.assertEqual(self.student.allergies, "Updated allergy")

    def test_partial_application_data_does_not_replace_unreadable_fields(self):
        self.app.data = {
            "step5-student": {
                "allergies": "Shellfish",
                "dietary_restrictions": "",
                "medical_notes": "",
            },
        }
        self.app.save()
        unknown_key = Fernet.generate_key()
        _write_encrypted(
            self.student,
            {
                "allergies": "Peanuts",
                "dietary_restrictions": "Vegetarian",
                "medical_notes": "Asthma inhaler needed",
            },
            Fernet(unknown_key),
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.student.refresh_from_db()
        self.assertEqual(
            Fernet(unknown_key).decrypt(self.student.allergies.encode()).decode(),
            "Peanuts",
        )
        self.assert_unrecoverable_failure_summary(
            out,
            self.student,
            ["allergies", "dietary_restrictions", "medical_notes"],
        )

    # -- skip conditions ---------------------------------------------------

    def test_unconverted_applications_do_not_restore_unreadable_values(self):
        self.app.status = Application.Status.SUBMITTED
        self.app.converted_student = None
        self.app.save()
        unknown_key = Fernet.generate_key()
        _write_encrypted(
            self.student,
            {"allergies": "Peanuts"},
            Fernet(unknown_key),
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.student.refresh_from_db()
        raw = self.student.__dict__.get("allergies")
        self.assertEqual(Fernet(unknown_key).decrypt(raw.encode()).decode(), "Peanuts")
        self.assert_unrecoverable_failure_summary(out, self.student, ["allergies"])

    def test_application_without_student_does_not_prevent_rotation(self):
        self.app.converted_student = None
        self.app.save()

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)
        self.assertIn("Done", out.getvalue())

    def test_application_without_medical_data_does_not_recover_values(self):
        self.app.data = {"step5-student": {}}
        self.app.save()
        unknown_key = Fernet.generate_key()
        _write_encrypted(
            self.student,
            {"allergies": "Peanuts"},
            Fernet(unknown_key),
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)
        self.assert_unrecoverable_failure_summary(out, self.student, ["allergies"])

    def test_no_converted_applications(self):
        """Command should succeed when there are no converted applications."""
        Application.objects.all().delete()
        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)
        self.assertIn("Updated: 0", out.getvalue())

    # -- dry-run -----------------------------------------------------------

    def test_dry_run_does_not_write(self):
        """--dry-run should report what would change without persisting."""
        old_key = Fernet.generate_key()
        old_fernet = Fernet(old_key)
        _write_encrypted(
            self.student,
            {"allergies": "Peanuts"},
            old_fernet,
        )

        out = StringIO()
        call_command(
            "reencrypt_encrypted_data",
            "--dry-run",
            old_file_key=old_key.decode(),
            stdout=out,
        )

        self.student.refresh_from_db()
        raw = self.student.__dict__.get("allergies")
        self.assertTrue(raw.startswith("gAAAAAB"))
        self.assertEqual(old_fernet.decrypt(raw.encode()).decode(), "Peanuts")
        self.assertIn("DRY-RUN", out.getvalue())

    # -- Unlinked students --------------------------------------------------

    def test_all_students_leaves_unlinked_legacy_ciphertext_unchanged(self):
        orphan = Student.objects.create(
            legal_first_name="Grace",
            last_name="Hopper",
            date_of_birth="2009-06-01",
            school=School.objects.create(name="Other High"),
            graduation_year=2027,
        )
        legacy = _legacy_fernet()
        _write_encrypted(
            orphan,
            {
                "allergies": "Latex",
                "dietary_restrictions": "Gluten-free",
                "medical_notes": "",
            },
            legacy,
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        orphan.refresh_from_db()
        self.assertEqual(legacy.decrypt(orphan.allergies.encode()).decode(), "Latex")
        self.assertEqual(
            legacy.decrypt(orphan.dietary_restrictions.encode()).decode(), "Gluten-free"
        )
        self.assertIn("Updated: 0", out.getvalue())

    def test_all_students_without_app_data_does_not_use_legacy_secret(self):
        orphan = Student.objects.create(
            legal_first_name="Alan",
            last_name="Turing",
            date_of_birth="2011-06-23",
            school=School.objects.create(name="CS High"),
            graduation_year=2029,
        )
        legacy = _legacy_fernet()
        _write_encrypted(
            orphan,
            {"allergies": "Pollen"},
            legacy,
        )

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        orphan.refresh_from_db()
        self.assertEqual(legacy.decrypt(orphan.allergies.encode()).decode(), "Pollen")
        self.assertIn("Updated: 0", out.getvalue())

    def test_rotation_skips_already_correct(self):
        self.student.allergies = "Peanuts"
        self.student.save()
        self.student.refresh_from_db()

        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)

        self.assertIn("Updated: 0", out.getvalue())

    def test_one_time_medical_repair_command_is_not_available(self):
        self.assertNotIn("reencrypt_student_medical", get_commands())

    # -- output summary ----------------------------------------------------

    def test_summary_line_printed(self):
        """The command should print a summary of how many students were processed."""
        out = StringIO()
        call_command("reencrypt_encrypted_data", stdout=out)
        output_text = out.getvalue()
        self.assertIn("Done", output_text)
