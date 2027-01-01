from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from attendance.models import AttendanceEvent, AttendanceSession
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Program,
    ProgramFeature,
    Student,
)
from programs.models.email_claims import ProfileEmailClaim


class ImportSyncTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "example.com",
            },
        )
        self.password = "password123"  # nosec B105
        self.user = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password=self.password,
        )
        self._scope_lead()

    def _scope_lead(self):
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.org,
            role="LeadMentor",
            defaults={"is_active": True},
        )
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="programs",
                codename__in=(
                    "add_student",
                    "add_adult",
                    "change_student",
                    "add_school",
                    "view_student",
                    "view_adult",
                ),
            )
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.org,
            login_email=self.user.email,
        )

    def _upload_csv(self, url_name, csv_text, extra_data=None, filename="import.csv"):
        payload = {
            "file": SimpleUploadedFile(
                filename, csv_text.encode("utf-8"), content_type="text/csv"
            )
        }
        if extra_data:
            payload.update(extra_data)
        return self.client.post(reverse(url_name), payload, follow=True)

    def test_imports_log_aggregate_counts_without_upload_data(self):
        cases = [
            (
                "student",
                "First Name,Last Name,Date of Birth\n"
                "PrivateStudent,Secret,2008-01-01\n,,\n",
            ),
            ("parent", "First Name,Last Name\nPrivateParent,Secret\n,\n"),
            ("mentor", "First Name,Last Name\nPrivateMentor,Secret\n,\n"),
            ("school", 'Name\nPrivateSchool\n""\n'),
        ]
        for kind, content in cases:
            with self.subTest(kind=kind):
                with self.assertLogs("programs.imports", level="INFO") as captured:
                    response = self._upload_csv(
                        f"{kind}_import", content, filename="PrivateFilename.csv"
                    )
                self.assertEqual(response.status_code, 200)
                log = "\n".join(captured.output)
                self.assertIn(f"import_type={kind}", log)
                self.assertIn(f"organization_id={self.org.pk}", log)
                self.assertIn("created=1", log)
                self.assertIn("updated=0", log)
                self.assertIn("skipped=1", log)
                self.assertNotIn("Private", log)
                self.assertNotIn("Secret", log)

    def test_relationship_dry_run_counts_are_distinguished(self):
        Student.objects.create(
            organization=self.org, legal_first_name="Ada", last_name="Example"
        )
        content = (
            "Legal First Name,Last Name,Primary Parent First Name,"
            "Primary Parent Last Name\n"
            "Ada,Example,PrivateParent,Example\n"
            "Missing,Student,PrivateParent,Example\n"
        )
        with self.assertLogs("programs.imports", level="INFO") as captured:
            response = self._upload_csv(
                "relationship_import", content, extra_data={"dry_run": "1"}
            )
        self.assertEqual(response.status_code, 200)
        log = "\n".join(captured.output)
        self.assertIn("import_type=relationship", log)
        self.assertIn(f"organization_id={self.org.pk}", log)
        self.assertIn("dry_run=True", log)
        self.assertIn("created=1", log)
        self.assertIn("skipped=1", log)
        self.assertNotIn("PrivateParent", log)
        self.assertFalse(Adult.objects.filter(organization=self.org).exists())

    def test_import_failure_logs_only_sanitized_error_and_keeps_message(self):
        for kind in ("student", "parent", "mentor", "school", "relationship"):
            with self.subTest(kind=kind):
                with (
                    patch(
                        "csv.DictReader",
                        side_effect=ValueError("private row and filename"),
                    ),
                    self.assertLogs("programs.imports", level="INFO") as captured,
                ):
                    response = self._upload_csv(
                        f"{kind}_import", "name\nprivate row", filename="private.csv"
                    )
                log = "\n".join(captured.output)
                self.assertIn(f"import_type={kind}", log)
                self.assertIn(f"organization_id={self.org.pk}", log)
                self.assertIn("error_type=ValueError", log)
                self.assertIn("status=failed", log)
                self.assertNotIn("private", log)
                self.assertIsNone(captured.records[0].exc_info)
                self.assertContains(response, "Import failed: private row and filename")

    def test_student_race_matching_failure_never_logs_exception_text(self):
        content = (
            "First Name,Last Name,Date of Birth,Race/Ethnicity\n"
            "PrivateStudent,Secret,2008-01-01,Private Race\n"
        )
        with (
            patch(
                "programs.utils.importing.specs_students.RaceEthnicity.match_from_text",
                side_effect=RuntimeError("private race data"),
            ),
            self.assertLogs("programs.imports", level="INFO") as captured,
        ):
            response = self._upload_csv("student_import", content)
        self.assertEqual(response.status_code, 200)
        log = "\n".join(captured.output)
        self.assertIn("status=completed", log)
        self.assertIn("errors=1", log)
        self.assertNotIn("private", log.lower())
        self.assertTrue(all(record.exc_info is None for record in captured.records))

    def test_updated_count_reflects_existing_record_changes(self):
        Adult.objects.create(
            organization=self.org,
            legal_first_name="Ada",
            last_name="Example",
            is_parent=False,
        )
        with self.assertLogs("programs.imports", level="INFO") as captured:
            response = self._upload_csv(
                "parent_import", "First Name,Last Name\nAda,Example\n"
            )
        self.assertEqual(response.status_code, 200)
        log = "\n".join(captured.output)
        self.assertIn("created=0", log)
        self.assertIn("updated=1", log)
        self.assertIn("skipped=0", log)

    def test_rejected_imports_are_logged_without_filename(self):
        cases = (
            ("missing_file", None, "No file uploaded."),
            (
                "unsupported_file",
                "private.pdf",
                "Unsupported file type. Please upload CSV.",
            ),
        )
        with self.assertLogs("programs.imports", level="INFO") as captured:
            for case, filename, message in cases:
                with self.subTest(case=case):
                    if filename is None:
                        response = self.client.post(
                            reverse("student_import"), {}, follow=True
                        )
                    else:
                        response = self._upload_csv(
                            "student_import", "private", filename=filename
                        )
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, message)
                    self.assertFalse(
                        Student.objects.filter(organization=self.org).exists()
                    )
        log = "\n".join(captured.output)
        self.assertIn("error_type=NoFile", log)
        self.assertIn("error_type=UnsupportedFileType", log)
        self.assertNotIn("private", log)

    def test_student_import_accepts_supported_csv_headers(self):
        csv_text = "\n".join(
            [
                "First Name,Legal First Name,Last Name,Date of Birth,School,Graduation Year,Active",
                "Ada,Augusta Ada,Lovelace,2005-12-10,Byron Academy,2027,Yes",
            ]
        )

        response = self._upload_csv("student_import", csv_text)

        self.assertEqual(response.status_code, 200)
        student = Student.objects.get(last_name="Lovelace")
        self.assertEqual(student.legal_first_name, "Augusta Ada")
        self.assertEqual(student.preferred_first_name, "Ada")
        self.assertEqual(student.graduation_year, 2027)

    def test_parent_import_marks_imported_adult_as_parent(self):
        csv_text = "\n".join(
            [
                "First Name,Last Name,Email,Phone Number",
                "Marie,Curie,marie.curie@example.com,412-555-1911",
            ]
        )

        response = self._upload_csv("parent_import", csv_text)

        self.assertEqual(response.status_code, 200)
        parent = Adult.objects.get(legal_first_name="Marie", last_name="Curie")
        self.assertTrue(parent.is_parent)

    def test_mentor_import_marks_existing_adult_as_mentor(self):
        adult = Adult.objects.create(legal_first_name="Grace", last_name="Hopper")
        self.assertFalse(adult.is_mentor)

        csv_text = "\n".join(
            [
                "First Name,Last Name,Personal Email,Andrew Email",
                "Grace,Hopper,grace.hopper@example.com,ghopper@andrew.cmu.edu",
            ]
        )

        response = self._upload_csv(
            "mentor_import", csv_text, extra_data={"overwrite": "1"}
        )

        self.assertEqual(response.status_code, 200)
        adult.refresh_from_db()
        self.assertTrue(adult.is_mentor)

    def test_relationship_import_links_even_without_relationship_label(self):
        student = Student.objects.create(
            legal_first_name="Katherine",
            preferred_first_name="Katherine",
            last_name="Johnson",
            date_of_birth="2008-08-26",
        )

        csv_text = "\n".join(
            [
                "Legal First Name,Last Name,Date of Birth,Primary Parent First Name,Primary Parent Last Name,Primary Parent Email,Primary Parent Relationship",
                "Katherine,Johnson,2008-08-26,Mary,Johnson,mary.johnson@example.com,",
            ]
        )

        response = self._upload_csv("relationship_import", csv_text)

        self.assertEqual(response.status_code, 200)
        rel = AdultStudentRelationship.objects.get(student=student)
        self.assertEqual(rel.relationship_to_student, "parent")

    def test_attendance_import_sets_optional_visitor_team_number(self):
        attendance_feature, _ = ProgramFeature.objects.get_or_create(
            key="attendance", defaults={"name": "Attendance"}
        )
        program = Program.objects.create(name="Offseason Event", organization=self.org)
        program.features.add(attendance_feature)

        csv_text = "\n".join(
            [
                "first_name,last_name,rfid,time_in_utc,time_out_utc,visitor_team_number",
                "Casey,Visitor,,2025-09-03T18:05:00Z,2025-09-03T19:05:00Z,3504",
            ]
        )

        response = self._upload_csv(
            "attendance_import", csv_text, extra_data={"program_id": str(program.id)}
        )

        self.assertEqual(response.status_code, 200)
        session = AttendanceSession.objects.get(program=program)
        self.assertEqual(session.visitor_name, "Casey Visitor")
        self.assertEqual(session.visitor_team_number, 3504)

        event = AttendanceEvent.objects.filter(
            program=program, event_type=AttendanceEvent.IN
        ).get()
        self.assertEqual(event.visitor_team_number, 3504)


class ImportEmailCoordinationTests(TestCase):
    """Each import writer must claim the cross-writer email lock before
    creating/updating a Student or Adult, so a concurrent writer (e.g. the
    application wizard) can't race it for the same organization/email."""

    def setUp(self):
        self.org = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "example.com",
            },
        )
        self.password = "password123"  # nosec B105
        self.user = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password=self.password,
        )
        self._scope_lead()

    def _scope_lead(self):
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.org,
            role="LeadMentor",
            defaults={"is_active": True},
        )
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="programs",
                codename__in=(
                    "add_student",
                    "add_adult",
                    "change_student",
                    "add_school",
                    "view_student",
                    "view_adult",
                ),
            )
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.org,
            login_email=self.user.email,
        )

    def _upload_csv(self, url_name, csv_text, extra_data=None, filename="import.csv"):
        payload = {
            "file": SimpleUploadedFile(
                filename, csv_text.encode("utf-8"), content_type="text/csv"
            )
        }
        if extra_data:
            payload.update(extra_data)
        return self.client.post(reverse(url_name), payload, follow=True)

    def _claimed(self, email):
        return ProfileEmailClaim.objects.filter(
            organization=self.org, normalized_email=email.lower()
        ).exists()

    def test_student_import_claims_student_and_parent_emails(self):
        csv_text = "\n".join(
            [
                "First Name,Last Name,Date of Birth,Email,Primary Parent First Name,"
                "Primary Parent Last Name,Primary Parent Email",
                "Ada,Lovelace,2005-12-10,ada@example.com,Anne,Byron,"
                "anne.byron@example.com",
            ]
        )
        response = self._upload_csv("student_import", csv_text)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Student.objects.filter(
                legal_first_name="Ada", last_name="Lovelace"
            ).exists()
        )
        self.assertTrue(self._claimed("ada@example.com"))
        self.assertTrue(self._claimed("anne.byron@example.com"))

    def test_parent_import_claims_email(self):
        csv_text = "\n".join(
            [
                "First Name,Last Name,Email",
                "Marie,Curie,marie.curie@example.com",
            ]
        )
        response = self._upload_csv("parent_import", csv_text)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._claimed("marie.curie@example.com"))

    def test_relationship_import_claims_new_parent_email(self):
        Student.objects.create(
            legal_first_name="Katherine",
            last_name="Johnson",
            date_of_birth="2008-08-26",
        )
        csv_text = "\n".join(
            [
                "Legal First Name,Last Name,Date of Birth,Primary Parent First Name,"
                "Primary Parent Last Name,Primary Parent Email",
                "Katherine,Johnson,2008-08-26,Mary,Johnson,mary.johnson@example.com",
            ]
        )
        response = self._upload_csv("relationship_import", csv_text)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._claimed("mary.johnson@example.com"))

    def test_mentor_import_claims_personal_and_org_email(self):
        csv_text = "\n".join(
            [
                "First Name,Last Name,Personal Email,Andrew Email",
                "Grace,Hopper,grace.hopper@example.com,ghopper@andrew.cmu.edu",
            ]
        )
        response = self._upload_csv("mentor_import", csv_text)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Adult.objects.get(legal_first_name="Grace").is_mentor)
        self.assertTrue(self._claimed("grace.hopper@example.com"))
        self.assertTrue(self._claimed("ghopper@andrew.cmu.edu"))


class ImportCompatibilityCsvTests(TestCase):
    def setUp(self):
        self.password = "password123"  # nosec B105
        self.org = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.org,
            {
                "org_account_enabled": True,
                "org_email_domain": "example.com",
            },
        )
        self.user = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password=self.password,
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.org,
            role="LeadMentor",
            defaults={"is_active": True},
        )
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="programs",
                codename__in=(
                    "add_student",
                    "add_adult",
                    "change_student",
                    "add_school",
                    "view_student",
                    "view_adult",
                ),
            )
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.org,
            login_email=self.user.email,
        )

    def _post_csv(self, import_url_name, csv_text):
        payload = {
            "file": SimpleUploadedFile(
                "import.csv", csv_text.encode("utf-8"), content_type="text/csv"
            )
        }
        return self.client.post(reverse(import_url_name), payload, follow=True)

    def test_student_import_invalid_date_fails_gracefully_with_message(self):
        csv_text = "\n".join(
            [
                "First Name,Legal First Name,Last Name,Date of Birth,School,Graduation Year,Active",
                "Ada,Augusta Ada,Lovelace,not-a-valid-date,Byron Academy,2028,Yes",
            ]
        )
        response = self._post_csv("student_import", csv_text)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Student.objects.count(), 0)
        messages_list = [
            m.message
            for m in (
                response.context["messages"]
                if response.context and "messages" in response.context
                else []
            )
        ]
        self.assertTrue(
            any("Errors 1" in msg for msg in messages_list),
            f"Expected a row error summary in {messages_list}",
        )
