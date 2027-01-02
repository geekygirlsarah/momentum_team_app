"""Tests for graduation year validation."""

from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from applications.forms import NOT_LISTED_SCHOOL, StudentInfoForm
from applications.models import Application, ApplicationStudentDraft
from applications.tests.access_helpers import verify_application_browser
from organizations.models import Organization
from programs.models import Program
from programs.utils.grades import calculate_graduation_year


class GraduationYearValidationReproductionTest(TestCase):
    def test_graduation_year_cannot_be_in_past(self):
        current_year = timezone.now().year
        past_year = current_year - 1
        data = {
            "legal_first_name": "Jane",
            "last_name": "Doe",
            "graduation_year": past_year,
        }
        form = StudentInfoForm(data=data)
        self.assertIn("graduation_year", form.errors)
        self.assertEqual(
            form.errors["graduation_year"],
            [f"Ensure this value is greater than or equal to {current_year}."],
        )

    def test_graduation_year_can_be_current_or_future(self):
        current_year = timezone.now().year
        for year in [current_year, current_year + 1]:
            data = {
                "legal_first_name": "Jane",
                "last_name": "Doe",
                "graduation_year": year,
            }
            form = StudentInfoForm(data=data)
            self.assertNotIn("graduation_year", form.errors)


class StudentInfoFormLabelTests(TestCase):
    def test_homeschool_choice_needs_no_name(self):
        form = StudentInfoForm(data={"school_name": "__homeschool__", "grade": "9"})
        form.is_valid()
        self.assertNotIn("school_name", form.errors)
        self.assertNotIn("school_name_other", form.errors)
        self.assertTrue(form.cleaned_data["is_homeschooled"])

    def test_unlisted_still_requires_name(self):
        form = StudentInfoForm(data={"school_name": NOT_LISTED_SCHOOL, "grade": "9"})
        self.assertIn("school_name_other", form.errors)

    def test_grade_label_references_july_1_of_school_year(self):
        # A program starting in the middle of the 2026-27 school year should
        # reference the July 1, 2026 rollover date, not the program start date.
        form = StudentInfoForm(program_start_date=date(2027, 1, 15))
        self.assertEqual(
            form.fields["grade"].label,
            "Grade going into the program as of July 1, 2026",
        )

    def test_grade_label_july_1_for_fall_start(self):
        # A program starting after July 1 belongs to the school year that is
        # beginning that summer (July 1 of the same calendar year).
        form = StudentInfoForm(program_start_date=date(2026, 9, 1))
        self.assertEqual(
            form.fields["grade"].label,
            "Grade going into the program as of July 1, 2026",
        )

    def test_school_name_offers_not_listed_option(self):
        form = StudentInfoForm()
        choice_values = [value for value, _ in form.fields["school_name"].choices]
        self.assertEqual(choice_values[-1], NOT_LISTED_SCHOOL)


class DerivedGraduationYearTests(TestCase):
    def test_program_school_year_rollover_and_missing_program_date(self):
        year = timezone.localdate().year + 1
        for program_date, expected in (
            (date(year, 6, 30), year + 2),
            (date(year, 7, 1), year + 3),
            (None, calculate_graduation_year("10")),
        ):
            with self.subTest(program_date=program_date):
                form = StudentInfoForm(
                    data={"grade": "10", "graduation_year": "invalid"},
                    program_start_date=program_date,
                    derive_graduation_year=True,
                )
                form.is_valid()
                self.assertEqual(form.cleaned_data["graduation_year"], expected)

    def test_invalid_grade_and_out_of_range_derived_year_are_rejected(self):
        for grade, program_date in (
            ("13", None),
            ("12", date(timezone.localdate().year - 2, 1, 1)),
        ):
            with self.subTest(grade=grade, program_date=program_date):
                form = StudentInfoForm(
                    data={"grade": grade},
                    program_start_date=program_date,
                    derive_graduation_year=True,
                )
                self.assertIn("grade", form.errors)


class StudentApplicationGradeTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Grade Test Organization", subdomain="grade-test"
        )
        self.program = Program.objects.create(
            organization=self.organization,
            name="Grade Test Program",
            start_date=date(timezone.localdate().year + 1, 7, 1),
            active=True,
        )
        self.client.defaults["HTTP_HOST"] = "grade-test.localhost"

    def test_homeschool_choice_saves_and_resumes_in_both_workflows(self):
        for version in (0, 1):
            with self.subTest(version=version):
                application = Application.objects.create(
                    organization=self.organization,
                    program=self.program,
                    applicant_type=Application.Type.STUDENT,
                    email=f"homeschooled-{version}@example.test",
                    email_verified_at=timezone.now(),
                    status=Application.Status.EMAIL_VERIFIED,
                    profile_workflow_version=version,
                )
                verify_application_browser(self.client, application)
                url = reverse("apply_step5", args=[application.application_id])
                response = self.client.post(
                    url,
                    {
                        "legal_first_name": "Grade",
                        "last_name": "Student",
                        "date_of_birth": (
                            timezone.localdate() - timedelta(days=14 * 365)
                        ).isoformat(),
                        "address": "123 Test Street",
                        "city": "Pittsburgh",
                        "state": "PA",
                        "zip_code": "15213",
                        "school_name": "__homeschool__",
                        "grade": "9",
                    },
                )
                self.assertEqual(response.status_code, 302)
                application.refresh_from_db()
                if version:
                    draft = ApplicationStudentDraft.objects.get(application=application)
                    self.assertTrue(draft.is_homeschooled)
                    self.assertFalse(draft.school_not_listed)
                    self.assertIsNone(draft.nces_school_id)
                else:
                    self.assertTrue(
                        application.data["step5-student"]["is_homeschooled"]
                    )
                response = self.client.get(url)
                self.assertEqual(
                    response.context["form"].initial["school_name"], "__homeschool__"
                )

    def test_selected_grade_determines_year_in_both_application_workflows(self):
        for version in (0, 1):
            with self.subTest(version=version):
                application = Application.objects.create(
                    organization=self.organization,
                    program=self.program,
                    applicant_type=Application.Type.STUDENT,
                    email=f"grade-{version}@example.test",
                    email_verified_at=timezone.now(),
                    status=Application.Status.EMAIL_VERIFIED,
                    profile_workflow_version=version,
                )
                verify_application_browser(self.client, application)
                url = reverse("apply_step5", args=[application.application_id])
                payload = {
                    "legal_first_name": "Grade",
                    "last_name": "Student",
                    "date_of_birth": (
                        timezone.localdate() - timedelta(days=14 * 365)
                    ).isoformat(),
                    "address": "123 Test Street",
                    "city": "Pittsburgh",
                    "state": "PA",
                    "zip_code": "15213",
                    "school_name": NOT_LISTED_SCHOOL,
                    "school_name_other": "Home school",
                }
                for grade, submitted_year in (
                    ("9", str(timezone.localdate().year + 1)),
                    ("0", "not-a-year"),
                    ("12", None),
                ):
                    with self.subTest(grade=grade, submitted_year=submitted_year):
                        data = {**payload, "grade": grade}
                        if submitted_year is not None:
                            data["graduation_year"] = submitted_year
                        response = self.client.post(
                            url,
                            data,
                        )
                        self.assertRedirects(
                            response,
                            reverse("apply_step6", args=[application.application_id]),
                            fetch_redirect_response=False,
                        )
                        if version == 1:
                            saved_year = ApplicationStudentDraft.objects.get(
                                application=application
                            ).graduation_year
                        else:
                            application.refresh_from_db()
                            saved_year = application.data["step5-student"][
                                "graduation_year"
                            ]
                        self.assertEqual(
                            saved_year,
                            calculate_graduation_year(grade, self.program.start_date),
                        )

    def test_program_start_change_requires_resubmission_in_both_workflows(self):
        start_date = self.program.start_date
        original_is_valid = StudentInfoForm.is_valid
        for version in (0, 1):
            with self.subTest(version=version):
                Program.objects.filter(pk=self.program.pk).update(start_date=start_date)
                application = Application.objects.create(
                    organization=self.organization,
                    program=self.program,
                    applicant_type=Application.Type.STUDENT,
                    email=f"changed-{version}@example.test",
                    email_verified_at=timezone.now(),
                    status=Application.Status.EMAIL_VERIFIED,
                    profile_workflow_version=version,
                )
                verify_application_browser(self.client, application)

                def validate_and_change_start(form):
                    valid = original_is_valid(form)
                    Program.objects.filter(pk=self.program.pk).update(
                        start_date=start_date + timedelta(days=365)
                    )
                    return valid

                with patch.object(
                    StudentInfoForm,
                    "is_valid",
                    autospec=True,
                    side_effect=validate_and_change_start,
                ):
                    response = self.client.post(
                        reverse("apply_step5", args=[application.application_id]),
                        {
                            "legal_first_name": "Grade",
                            "last_name": "Student",
                            "date_of_birth": (
                                timezone.localdate() - timedelta(days=14 * 365)
                            ).isoformat(),
                            "address": "123 Test Street",
                            "city": "Pittsburgh",
                            "state": "PA",
                            "zip_code": "15213",
                            "school_name": NOT_LISTED_SCHOOL,
                            "school_name_other": "Home school",
                            "grade": "9",
                        },
                    )
                self.assertContains(response, "The selected program changed")
                application.refresh_from_db()
                self.assertNotIn("step5-student", application.data)
                self.assertFalse(
                    ApplicationStudentDraft.objects.filter(
                        application=application
                    ).exists()
                )
