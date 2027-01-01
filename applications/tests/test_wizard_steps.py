"""Tests for the application wizard Steps 5-9 (student info through confirm)."""

from __future__ import annotations

import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from applications.forms import NOT_LISTED_SCHOOL
from applications.models import (
    Application,
    ApplicationStudentDraft,
    ProgramApplicationQuestion,
)
from applications.tests.access_helpers import verify_application_browser
from applications.views import steps_student
from organizations.models import UserOrganizationMembership
from programs.models import Adult, AdultStudentRelationship, Program, School, Student

# Step 5 rejects applicants older than 18, so DOBs are anchored to today rather
# than hardcoded to a fixed year (which would quietly start failing once that
# date turned 18). 15 years old sits comfortably inside the limit.
_FIFTEEN_YEAR_OLD_DOB = (
    timezone.localdate() - datetime.timedelta(days=15 * 365)
).strftime("%Y-%m-%d")


def _nces_school(*, ncessch="420000000001", name="Pittsburgh High"):
    from programs.models import NCESSchool

    school, _ = NCESSchool.objects.get_or_create(
        ncessch=ncessch,
        defaults={
            "catalog_id": ncessch,
            "lea_id": "4200001",
            "name": name,
            "city": "Pittsburgh",
            "state": "PA",
            "zip_code": "15213",
        },
    )
    return school


def _verified(**kwargs):
    """Convenience: create an application that has cleared Steps 1-4."""
    defaults = dict(
        applicant_type=Application.Type.PARENT,
        email="parent@example.com",
        current_step=5,
        email_verified_at=timezone.now(),
        status=Application.Status.EMAIL_VERIFIED,
    )
    defaults.update(kwargs)
    return Application.objects.create(**defaults)


def _parent_info_payload(email):
    return {
        "legal_first_name": "Pat",
        "last_name": "Parent",
        "relationship_to_student": "parent",
        "email": email,
        "address": "123 Main St",
        "city": "Pittsburgh",
        "state": "PA",
        "zip_code": "15213",
        "phone_number": "555-444-1212",
        "phone_type": "cell",
        "email_updates": "on",
    }


class Step5StudentInfoTests(TestCase):
    def setUp(self):
        School.objects.get_or_create(name="Pittsburgh High")
        today = timezone.localdate()
        self.program = Program.objects.create(
            name="Spring 2030",
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=120),
            active=True,
        )
        mail.outbox = []

    def test_step5_redirects_to_step3_if_email_not_verified(self):
        start_response = self.client.post(reverse("apply_start"))
        app_id = resolve(start_response.url).kwargs["application_id"]
        response = self.client.post(
            reverse("apply_step2", kwargs={"application_id": app_id}),
            {"applicant_type": "parent", "email": "parent@example.com"},
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app_id}),
            fetch_redirect_response=False,
        )
        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app_id})
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app_id}),
            fetch_redirect_response=False,
        )
        app = Application.objects.get(application_id=app_id)
        self.assertIsNone(app.email_verified_at)

    def test_step5_get_prefills_for_existing_student_email(self):
        Student.objects.create(
            legal_first_name="Ada",
            last_name="Lovelace",
            personal_email="ada@example.com",
            address="123 Science Way",
            city="London",
            state="PA",
            zip_code="SW1",
        )
        app = _verified(
            applicant_type=Application.Type.STUDENT, email="ada@example.com"
        )
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Ada"')
        self.assertContains(response, 'value="Lovelace"')
        self.assertContains(response, 'value="123 Science Way"')
        self.assertContains(response, 'value="London"')
        self.assertContains(response, 'value="SW1"')

    def test_step5_matches_unique_student_organization_email_case_insensitively(self):
        Student.objects.create(
            legal_first_name="OrgEmailStudent",
            last_name="Applicant",
            org_email="ORG-STUDENT@example.com",
            address="Organization Email Address",
        )
        app = _verified(
            applicant_type=Application.Type.STUDENT,
            email="org-student@EXAMPLE.com",
        )
        verify_application_browser(
            self.client, app, expected_recipient="org-student@example.com"
        )

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "OrgEmailStudent")
        self.assertContains(response, "Organization Email Address")

    def test_step5_does_not_prefill_student_when_email_matches_an_adult(self):
        Student.objects.create(
            legal_first_name="AmbiguousStudent",
            last_name="Applicant",
            personal_email="shared@example.com",
            address="Private Student Address",
        )
        Adult.objects.create(
            legal_first_name="DifferentPerson",
            last_name="Applicant",
            personal_email="shared@example.com",
            address="Private Adult Address",
        )
        app = _verified(
            applicant_type=Application.Type.STUDENT, email="shared@example.com"
        )
        verify_application_browser(self.client, app)

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "AmbiguousStudent")
        self.assertNotContains(response, "Private Student Address")
        self.assertNotContains(response, "Private Adult Address")

    def test_step5_does_not_prefill_when_multiple_students_share_email(self):
        for first_name, address in (
            ("FirstAmbiguousStudent", "First Private Address"),
            ("SecondAmbiguousStudent", "Second Private Address"),
        ):
            Student.objects.create(
                legal_first_name=first_name,
                last_name="Applicant",
                personal_email="shared-students@example.com",
                address=address,
            )
        app = _verified(
            applicant_type=Application.Type.STUDENT,
            email="shared-students@example.com",
        )
        verify_application_browser(self.client, app)

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "FirstAmbiguousStudent")
        self.assertNotContains(response, "SecondAmbiguousStudent")
        self.assertNotContains(response, "First Private Address")
        self.assertNotContains(response, "Second Private Address")

    def test_step5_withholds_guardian_student_picker_for_ambiguous_email(self):
        adult = Adult.objects.create(
            legal_first_name="Guardian",
            last_name="Applicant",
            personal_email="shared-family@example.com",
            is_parent=True,
        )
        Student.objects.create(
            legal_first_name="PrivateLinkedChild",
            last_name="Applicant",
            personal_email="shared-family@example.com",
            primary_contact=adult,
        )
        app = _verified(
            applicant_type=Application.Type.PARENT,
            email="shared-family@example.com",
        )
        verify_application_browser(self.client, app)

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "PrivateLinkedChild")

    def test_step5_matches_unique_guardian_organization_email_case_insensitively(self):
        adult = Adult.objects.create(
            legal_first_name="OrgEmailGuardian",
            last_name="Applicant",
            org_email="ORG-GUARDIAN@example.com",
            is_parent=True,
        )
        Student.objects.create(
            legal_first_name="OrgEmailGuardianChild",
            last_name="Applicant",
            primary_contact=adult,
        )
        app = _verified(
            applicant_type=Application.Type.PARENT,
            email="org-guardian@EXAMPLE.com",
        )
        verify_application_browser(
            self.client, app, expected_recipient="org-guardian@example.com"
        )

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "OrgEmailGuardianChild")

    def test_step5_rejects_student_profile_link_if_email_becomes_ambiguous(self):
        Student.objects.create(
            legal_first_name="ReturningStudent",
            last_name="Applicant",
            personal_email="returning@example.com",
        )
        app = _verified(
            applicant_type=Application.Type.STUDENT, email="returning@example.com"
        )
        verify_application_browser(self.client, app)
        payload = {
            "legal_first_name": "Updated",
            "preferred_first_name": "",
            "last_name": "Applicant",
            "pronouns": "",
            "personal_email": "returning@example.com",
            "address": "123 Main St",
            "city": "Pittsburgh",
            "state": "PA",
            "zip_code": "15213",
            "phone_number": "",
            "school_name": _nces_school().ncessch,
            "grade": "9",
            "graduation_year": "",
            "tshirt_size": "M",
            "allergies": "",
            "dietary_restrictions": "",
            "medical_notes": "",
            "date_of_birth": _FIFTEEN_YEAR_OLD_DOB,
        }
        original_save_step_data = steps_student._save_step_data

        def add_ambiguous_identity_then_save(*args, **kwargs):
            Adult.objects.create(
                legal_first_name="ConcurrentDifferentPerson",
                last_name="Applicant",
                personal_email="returning@example.com",
            )
            return original_save_step_data(*args, **kwargs)

        with patch.object(
            steps_student,
            "_save_step_data",
            side_effect=add_ambiguous_identity_then_save,
        ):
            response = self.client.post(
                reverse("apply_step5", kwargs={"application_id": app.application_id}),
                payload,
            )

        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertNotIn("step5-student", app.data)

    def test_step5_post_saves_data_and_advances_to_step6(self):
        app = _verified()
        verify_application_browser(self.client, app)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": app.application_id}),
            {
                "legal_first_name": "Grace",
                "preferred_first_name": "",
                "last_name": "Hopper",
                "pronouns": "",
                "personal_email": "grace@example.com",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "phone_number": "",
                "school_name": _nces_school().ncessch,
                "grade": "9",
                "graduation_year": "",
                "tshirt_size": "M",
                "allergies": "",
                "dietary_restrictions": "",
                "medical_notes": "",
                "date_of_birth": _FIFTEEN_YEAR_OLD_DOB,
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(
            app.data.get("step5-student", {}).get("legal_first_name"), "Grace"
        )
        self.assertGreaterEqual(app.current_step, 6)

    def test_legacy_school_name_is_prefilled_as_unlisted(self):
        app = _verified(data={"step5-student": {"school_name": "Old Local School"}})
        verify_application_browser(self.client, app)

        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["form"].initial["school_name"], NOT_LISTED_SCHOOL
        )
        self.assertEqual(
            response.context["form"].initial["school_name_other"],
            "Old Local School",
        )

    def test_step5_picker_shown_for_parent_with_existing_children(self):
        adult = Adult.objects.create(
            legal_first_name="Pat",
            last_name="Parent",
            personal_email="parent@example.com",
            is_parent=True,
        )
        student_a = Student.objects.create(
            preferred_first_name="Anna",
            last_name="Smith",
            primary_contact=adult,
        )
        Student.objects.create(
            legal_first_name="Bea",
            last_name="Smith",
            primary_contact=adult,
        )
        app = _verified(email="parent@example.com")
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Anna")
        self.assertContains(response, "Bea")
        response2 = self.client.post(
            reverse("apply_step5", kwargs={"application_id": app.application_id}),
            {"student": str(student_a.pk), "_pick_student": "1"},
        )
        self.assertEqual(response2.status_code, 200)
        self.assertContains(response2, 'value="Anna"')


class Step6ExperienceTests(TestCase):
    def setUp(self):
        self.app = _verified(current_step=6)
        verify_application_browser(self.client, self.app)

    def test_step6_get_renders(self):
        response = self.client.get(
            reverse("apply_step6", kwargs={"application_id": self.app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Experience and interest")

    def test_step6_post_saves_and_advances(self):
        response = self.client.post(
            reverse("apply_step6", kwargs={"application_id": self.app.application_id}),
            {
                "interest_reason": "I love robots",
                "hoped_gains": "Knowledge",
                "prior_robotics_experience": "None",
                "referral_source": "Friend",
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step7", kwargs={"application_id": self.app.application_id}),
            fetch_redirect_response=False,
        )
        self.app.refresh_from_db()
        self.assertEqual(
            self.app.data["step6-experience"]["interest_reason"], "I love robots"
        )
        self.assertEqual(self.app.current_step, 7)


class Step7PrimaryParentTests(TestCase):
    def setUp(self):
        mail.outbox = []

    def test_primary_parent_email_must_differ_from_secondary_parent(self):
        app = _verified(
            current_step=7,
            data={"step8-secondaryparent": {"email": "guardian@example.com"}},
        )
        verify_application_browser(self.client, app)

        response = self.client.post(
            reverse("apply_step7", kwargs={"application_id": app.application_id}),
            _parent_info_payload("GUARDIAN@example.com"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        app.refresh_from_db()
        self.assertNotIn("step7-primaryparent", app.data)

    def test_parent_handoff_email_must_differ_from_secondary_parent(self):
        app = _verified(
            applicant_type=Application.Type.STUDENT,
            current_step=7,
            data={"step8-secondaryparent": {"email": "guardian@example.com"}},
        )
        verify_application_browser(self.client, app)

        response = self.client.post(
            reverse("apply_step7", kwargs={"application_id": app.application_id}),
            {"parent_email": "GUARDIAN@example.com"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("parent_email", response.context["handoff_form"].errors)
        app.refresh_from_db()
        self.assertNotIn("step7_handoff", app.data)
        self.assertEqual(app.status, Application.Status.EMAIL_VERIFIED)
        self.assertEqual(mail.outbox, [])

    def test_student_initiated_no_existing_parent_shows_handoff(self):
        app = _verified(
            applicant_type=Application.Type.STUDENT,
            email="kid@example.com",
            current_step=7,
        )
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email my adult contact")

    def test_student_handoff_post_emails_parent_and_redirects_to_start(self):
        app = _verified(
            applicant_type=Application.Type.STUDENT,
            email="kid@example.com",
            current_step=7,
        )
        verify_application_browser(self.client, app)
        response = self.client.post(
            reverse("apply_step7", kwargs={"application_id": app.application_id}),
            {"parent_email": "guardian@example.com"},
        )
        self.assertRedirects(
            response, reverse("apply_start"), fetch_redirect_response=False
        )
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.AWAITING_PARENT)
        self.assertEqual(
            app.data.get("step7_handoff", {}).get("parent_email"),
            "guardian@example.com",
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("guardian@example.com", mail.outbox[0].to)
        self.assertIn(app.application_id, mail.outbox[0].body)

    def test_parent_with_existing_adult_record_prefills_form(self):
        Adult.objects.create(
            legal_first_name="Pat",
            last_name="Parent",
            personal_email="parent@example.com",
            phone_number="555-444-1212",
            phone_type="cell",
            is_parent=True,
        )
        app = _verified(email="parent@example.com", current_step=7)
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Pat"')
        self.assertContains(response, 'value="Parent"')
        self.assertContains(response, "555-444-1212")

    def test_parent_form_post_saves_and_advances_to_step8(self):
        app = _verified()
        verify_application_browser(self.client, app)
        response = self.client.post(
            reverse("apply_step7", kwargs={"application_id": app.application_id}),
            {
                "legal_first_name": "Pat",
                "last_name": "Parent",
                "relationship_to_student": "parent",
                "email": "parent@example.com",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "phone_number": "555-444-1212",
                "phone_type": "cell",
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(
            app.data.get("step7-primaryparent", {}).get("legal_first_name"), "Pat"
        )
        self.assertGreaterEqual(app.current_step, 8)


class Step8SecondaryParentTests(TestCase):
    def test_secondary_parent_is_required(self):
        app = _verified(current_step=8)
        verify_application_browser(self.client, app)
        response = self.client.post(
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            {"skip": "1"},
        )
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertNotIn("step8-secondaryparent", app.data or {})

    def test_filled_form_saves_and_advances(self):
        app = _verified(current_step=8)
        verify_application_browser(self.client, app)
        response = self.client.post(
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            {
                "legal_first_name": "Sam",
                "last_name": "Spouse",
                "relationship_to_student": "guardian",
                "email": "",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "phone_number": "555-444-1212",
                "phone_type": "cell",
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(
            app.data.get("step8-secondaryparent", {}).get("legal_first_name"), "Sam"
        )

    def test_secondary_parent_email_must_differ_from_primary_parent(self):
        app = _verified(
            current_step=8,
            data={"step7-primaryparent": {"email": "Guardian@example.com"}},
        )
        verify_application_browser(self.client, app)

        response = self.client.post(
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            _parent_info_payload("guardian@example.com"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        app.refresh_from_db()
        self.assertNotIn("step8-secondaryparent", app.data)


class Step6CustomQuestionTests(TestCase):
    def setUp(self):
        self.app = _verified(current_step=6)
        verify_application_browser(self.client, self.app)

    def test_step6_renders_and_freezes_program_questions(self):
        program = Program.objects.create(
            organization=self.app.organization, name="Question program"
        )
        self.app.program = program
        self.app.save(update_fields=["program"])
        question = ProgramApplicationQuestion.objects.create(
            organization=self.app.organization,
            program=program,
            text="What would you like to learn?",
            is_required=True,
        )

        response = self.client.get(
            reverse("apply_step6", kwargs={"application_id": self.app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, question.text)
        self.assertTrue(response.context["form"].initial["experience_version"])
        self.app.refresh_from_db()
        self.assertEqual(self.app.data["_custom_question_program_id"], program.pk)
        self.assertEqual(
            self.app.data["step6-custom"],
            [
                {
                    "question_id": str(question.question_id),
                    "question_text": question.text,
                    "required": True,
                    "answer": "",
                }
            ],
        )

    def test_step6_saves_custom_answers_with_fixed_answers(self):
        program = Program.objects.create(
            organization=self.app.organization, name="Question program"
        )
        self.app.program = program
        self.app.save(update_fields=["program"])
        required = ProgramApplicationQuestion.objects.create(
            organization=self.app.organization,
            program=program,
            text="Required question?",
            is_required=True,
        )
        optional = ProgramApplicationQuestion.objects.create(
            organization=self.app.organization,
            program=program,
            text="Optional question?",
        )
        url = reverse("apply_step6", kwargs={"application_id": self.app.application_id})
        get_response = self.client.get(url)
        version = get_response.context["form"].initial["experience_version"]

        response = self.client.post(
            url,
            {
                "experience_version": version,
                "interest_reason": "I like robotics.",
                f"question_{required.question_id}": "Build useful skills.",
                f"question_{optional.question_id}": "Meet other students.",
            },
        )

        self.assertRedirects(
            response,
            reverse("apply_step7", kwargs={"application_id": self.app.application_id}),
            fetch_redirect_response=False,
        )
        self.app.refresh_from_db()
        self.assertEqual(
            self.app.data["step6-experience"]["interest_reason"],
            "I like robotics.",
        )
        self.assertEqual(
            [item["answer"] for item in self.app.data["step6-custom"]],
            ["Build useful skills.", "Meet other students."],
        )

    def test_step6_rejects_stale_custom_answers(self):
        program = Program.objects.create(
            organization=self.app.organization, name="Question program"
        )
        self.app.program = program
        self.app.save(update_fields=["program"])
        question = ProgramApplicationQuestion.objects.create(
            organization=self.app.organization,
            program=program,
            text="Question?",
            is_required=True,
        )
        url = reverse("apply_step6", kwargs={"application_id": self.app.application_id})
        get_response = self.client.get(url)
        stale_version = get_response.context["form"].initial["experience_version"]
        self.app.refresh_from_db()
        self.app.data["step6-custom"][0]["answer"] = "Newer answer"
        self.app.data["step6-experience"] = {"interest_reason": "Newer response"}
        self.app.save(update_fields=["data"])

        response = self.client.post(
            url,
            {
                "experience_version": stale_version,
                "interest_reason": "Stale response",
                f"question_{question.question_id}": "Stale answer",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "answers changed")
        self.app.refresh_from_db()
        self.assertEqual(self.app.data["step6-custom"][0]["answer"], "Newer answer")
        self.assertEqual(
            self.app.data["step6-experience"]["interest_reason"], "Newer response"
        )


class Step9ConfirmTests(TestCase):
    def setUp(self):
        today = timezone.localdate()
        self.program = Program.objects.create(
            name="Spring 2030",
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=120),
            active=True,
        )
        mail.outbox = []

    def _verified_with_data(self):
        app = _verified(
            program=self.program,
            current_step=9,
            data={
                "step5-student": {"legal_first_name": "Grace", "last_name": "Hopper"},
                "step7-primaryparent": {
                    "legal_first_name": "Pat",
                    "last_name": "Parent",
                    "email": "parent@example.com",
                    "email_updates": True,
                },
                "step8-secondaryparent": {
                    "legal_first_name": "Sam",
                    "last_name": "Spouse",
                    "relationship_to_student": "guardian",
                },
            },
        )
        verify_application_browser(self.client, app)
        return app

    def test_get_renders_review_with_collected_data(self):
        app = self._verified_with_data()
        response = self.client.get(
            reverse("apply_step9", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Grace")
        self.assertContains(response, "Pat")
        self.assertContains(response, self.program.name)

    def test_post_without_confirm_stays_on_page(self):
        app = self._verified_with_data()
        response = self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {},
        )
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertNotEqual(app.status, Application.Status.SUBMITTED)

    def test_post_confirms_and_submits_application(self):
        app = self._verified_with_data()
        lead = get_user_model().objects.create_user(
            username="step9-confirmation-lead",
            email="step9-lead@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=lead,
            organization=app.organization,
            role="LeadMentor",
            is_active=True,
        )
        Adult.objects.create(
            user=lead,
            organization=app.organization,
            legal_first_name="Lead",
            last_name="Mentor",
            personal_email="step9-contact@example.test",
        )
        response = self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {"confirm": "on"},
        )
        self.assertRedirects(
            response,
            reverse("apply_submitted", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(app.status, Application.Status.SUBMITTED)
        self.assertIsNotNone(app.submitted_at)
        self.assertEqual(len(mail.outbox), 2)
        recipients = {addr for m in mail.outbox for addr in m.to}
        self.assertIn(app.email, recipients)
        self.assertIn("parent@example.com", recipients)
        self.assertIn("step9-contact@example.test", recipients)
        self.assertNotIn("step9-lead@example.test", recipients)
        confirm_msgs = [
            m for m in mail.outbox if "step9-contact@example.test" not in m.to
        ]
        self.assertEqual(len(confirm_msgs), 1)
        confirm = confirm_msgs[0]
        self.assertIn(app.email, confirm.to)
        self.assertIn("parent@example.com", confirm.to)

    def test_confirmation_displays_frozen_custom_question_answers(self):
        app = self._verified_with_data()
        question = ProgramApplicationQuestion.objects.create(
            organization=app.organization,
            program=self.program,
            text="What would you like to learn?",
            is_required=True,
        )
        app.data["step6-custom"] = [
            {
                "question_id": str(question.question_id),
                "question_text": question.text,
                "required": True,
                "answer": "Build useful skills.",
            }
        ]
        app.data["_custom_question_program_id"] = self.program.pk
        app.save(update_fields=["data"])

        response = self.client.get(
            reverse("apply_step9", kwargs={"application_id": app.application_id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, question.text)
        self.assertContains(response, "Build useful skills.")

    def test_direct_confirmation_requires_configured_questions_to_be_seen(self):
        app = self._verified_with_data()
        ProgramApplicationQuestion.objects.create(
            organization=app.organization,
            program=self.program,
            text="Required question?",
            is_required=True,
        )

        response = self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {"confirm": "on"},
        )

        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertNotEqual(app.status, Application.Status.SUBMITTED)

    def test_confirmation_rejects_unanswered_required_snapshot(self):
        app = self._verified_with_data()
        question = ProgramApplicationQuestion.objects.create(
            organization=app.organization,
            program=self.program,
            text="Required question?",
            is_required=True,
        )
        app.data["step6-custom"] = [
            {
                "question_id": str(question.question_id),
                "question_text": question.text,
                "required": True,
                "answer": "",
            }
        ]
        app.data["_custom_question_program_id"] = self.program.pk
        app.save(update_fields=["data"])

        response = self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {"confirm": "on"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Required custom questions are unanswered")
        app.refresh_from_db()
        self.assertNotEqual(app.status, Application.Status.SUBMITTED)

    def test_submit_sends_only_parent_when_student_has_no_email(self):
        app = _verified(
            program=self.program,
            current_step=9,
            email="parent@example.com",
            data={
                "step5-student": {"legal_first_name": "Ada", "last_name": "Lovelace"},
                "step7-primaryparent": {
                    "legal_first_name": "Pat",
                    "last_name": "Parent",
                    "email": "parent@example.com",
                    "email_updates": True,
                },
                "step8-secondaryparent": {
                    "legal_first_name": "Sam",
                    "last_name": "Spouse",
                    "relationship_to_student": "guardian",
                },
            },
        )
        verify_application_browser(self.client, app)
        self.client.post(
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            {"confirm": "on"},
        )
        confirm_msgs = [
            m for m in mail.outbox if "leads@girlsofsteelrobotics.org" not in m.to
        ]
        self.assertEqual(len(confirm_msgs), 1)
        self.assertEqual(confirm_msgs[0].to, ["parent@example.com"])

    def test_submitted_page_renders(self):
        app = self._verified_with_data()
        app.status = Application.Status.SUBMITTED
        app.submitted_at = timezone.now()
        app.current_step = 10
        app.save()
        response = self.client.get(
            reverse("apply_submitted", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, app.application_id)


class Step5ValidationTests(TestCase):
    """Step 5 form validation: birthdate, grade, and t-shirt field."""

    def setUp(self):
        School.objects.get_or_create(name="Pittsburgh High")
        self.app = Application.objects.create(
            applicant_type=Application.Type.STUDENT,
            email="student@example.com",
            current_step=5,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        verify_application_browser(self.client, self.app)

    def test_birthdate_required(self):
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
            follow=True,
        )
        self.assertContains(response, "This field is required")

    def test_birthdate_future_date_invalid(self):
        future_date = timezone.localdate() + datetime.timedelta(days=1)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": future_date.strftime("%Y-%m-%d"),
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
            follow=True,
        )
        self.assertContains(response, "Date of birth cannot be in the future")

    def test_birthdate_19_older_invalid(self):
        dob = timezone.localdate() - datetime.timedelta(days=20 * 365)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
            follow=True,
        )
        self.assertContains(response, "must be 18 or younger")

    def test_birthdate_young_allowed_with_confirmation(self):
        dob = timezone.localdate() - datetime.timedelta(days=4 * 365)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
            follow=True,
        )
        self.assertContains(response, "seems a bit young")
        self.assertContains(response, "I confirm this birthdate is correct")

        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "confirm_age": "on",
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
            follow=True,
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": self.app.application_id}),
        )

    def test_step5_shows_not_listed_school_option(self):
        response = self.client.get(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="__not_listed__"')
        self.assertContains(response, "My school isn&#x27;t listed")

    def test_step5_not_listed_school_is_saved_as_flag(self):
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": _FIFTEEN_YEAR_OLD_DOB,
                "school_name": NOT_LISTED_SCHOOL,
                "school_name_other": "Homeschool Academy",
                "grade": "9",
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": self.app.application_id}),
            fetch_redirect_response=False,
        )
        self.app.refresh_from_db()
        if self.app.profile_workflow_version == 1:
            draft = ApplicationStudentDraft.objects.get(application=self.app)
            self.assertTrue(draft.school_not_listed)
            self.assertIsNone(draft.nces_school_id)
            self.assertEqual(draft.school_name, "Homeschool Academy")
        else:
            step5 = self.app.data.get("step5-student", {})
            self.assertTrue(step5.get("_school_not_listed"))
            self.assertEqual(step5.get("school_name"), "")

    def test_step5_rejects_school_name_not_on_file(self):
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": _FIFTEEN_YEAR_OLD_DOB,
                "school_name": "Some School That Does Not Exist",
                "grade": "9",
            },
        )
        self.assertContains(
            response, "Select a valid school from the list.", status_code=200
        )


class GradeValidationTests(TestCase):
    def setUp(self):
        self.school, _ = School.objects.get_or_create(name="Pittsburgh High")
        from programs.models import NCESSchool

        self.nces_school = NCESSchool.objects.create(
            catalog_id="420000000001",
            ncessch="420000000001",
            lea_id="4200001",
            name="Pittsburgh High",
            city="Pittsburgh",
            state="PA",
            zip_code="15213",
        )
        self.program = Program.objects.create(
            name="Summer Camp",
            start_date=timezone.now().date() + datetime.timedelta(days=30),
            end_date=timezone.now().date() + datetime.timedelta(days=35),
            grade_range_start=4,
            grade_range_end=6,
            active=True,
        )
        self.app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            program=self.program,
            current_step=5,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
        )
        verify_application_browser(self.client, self.app)

    def test_grade_within_range_no_warning(self):
        dob = timezone.localdate() - datetime.timedelta(days=10 * 365)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "school_name": self.nces_school.ncessch,
                "grade": "5",
            },
            follow=True,
        )
        self.assertNotContains(
            response, "seems to be outside the recommended grade range"
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": self.app.application_id}),
        )

    def test_grade_outside_range_requires_confirmation(self):
        dob = timezone.localdate() - datetime.timedelta(days=13 * 365)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "school_name": self.nces_school.ncessch,
                "grade": "8",
            },
            follow=True,
        )
        self.assertContains(response, "seems to be outside the recommended grade range")
        self.assertContains(response, "I confirm this grade is correct")

        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": self.app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "date_of_birth": dob.strftime("%Y-%m-%d"),
                "school_name": self.nces_school.ncessch,
                "grade": "8",
                "confirm_grade": "on",
            },
            follow=True,
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": self.app.application_id}),
        )


class TshirtFieldTests(TestCase):
    def test_tshirt_field_presence_by_default(self):
        from applications.forms import StudentInfoForm

        form = StudentInfoForm()
        self.assertIn("tshirt_size", form.fields)

    def test_tshirt_field_removable(self):
        from applications.forms import StudentInfoForm

        form = StudentInfoForm(tshirt_enabled=False)
        self.assertNotIn("tshirt_size", form.fields)

    def test_tshirt_field_present_when_enabled(self):
        from applications.forms import StudentInfoForm

        form = StudentInfoForm(tshirt_enabled=True)
        self.assertIn("tshirt_size", form.fields)


class RenumberingTests(TestCase):
    def setUp(self):
        School.objects.get_or_create(name="Pittsburgh High")

    def test_step5_post_advances_to_step6(self):
        app = _verified()
        verify_application_browser(self.client, app)
        date_of_birth_year_string = str(datetime.date.today().year - 12)
        response = self.client.post(
            reverse("apply_step5", kwargs={"application_id": app.application_id}),
            {
                "legal_first_name": "Grace",
                "last_name": "Hopper",
                "personal_email": "grace@example.com",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "tshirt_size": "M",
                "date_of_birth": date_of_birth_year_string + "-01-01",
                "school_name": _nces_school().ncessch,
                "grade": "9",
            },
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_step_urls_and_views(self):
        app = _verified()
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Primary adult contact")

        response = self.client.get(
            reverse("apply_step8", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Secondary adult contact")

        response = self.client.get(
            reverse("apply_step9", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Review and submit")


class Step8RepopulationTests(TestCase):
    def setUp(self):
        self.program = Program.objects.create(
            name="Spring 2030",
            start_date=timezone.localdate() + datetime.timedelta(days=60),
            end_date=timezone.localdate() + datetime.timedelta(days=120),
            active=True,
        )

    def test_step8_repopulates_when_navigating_back(self):
        app = _verified(program=self.program, current_step=8)
        verify_application_browser(self.client, app)
        app.data = {"step5-student": {"address": "123 Main St"}}
        app.save()

        self.client.post(
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            {
                "legal_first_name": "Secondary",
                "last_name": "Parent",
                "relationship_to_student": "guardian",
                "email": "secondary@example.com",
                "address": "123 Main St",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "phone_number": "123-456-7890",
                "phone_type": "cell",
            },
        )

        app.refresh_from_db()
        self.assertEqual(app.current_step, 9)
        self.assertIn("step8-secondaryparent", app.data)

        response = self.client.get(
            reverse("apply_step8", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Secondary"')


class SwapParentsViewTests(TestCase):
    """Tests for the swap-parents endpoint."""

    def _create_application(self, **fields):
        response = self.client.post(reverse("apply_start"))
        application_id = resolve(response.url).kwargs["application_id"]
        application = Application.objects.get(application_id=application_id)
        for field, value in fields.items():
            setattr(application, field, value)
        if fields:
            application.save()
        return application

    def _verify_browser_access(self, application):
        access_url = reverse(
            "apply_browser_verification",
            kwargs={"application_id": application.application_id},
        )
        with patch(
            "applications.views.browser.generate_otp_code", return_value="123456"
        ):
            with patch("applications.views.browser.send_otp_email"):
                self.client.post(access_url, {"action": "send"})
        response = self.client.post(access_url, {"code": "123456"})
        self.assertEqual(response.status_code, 302)
        return response

    def _app_with_both_parents(self, **kwargs):
        defaults = dict(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=8,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step7-primaryparent": {
                    "legal_first_name": "Joe",
                    "last_name": "Primary",
                    "email": "joe@example.com",
                    "email_updates": True,
                },
                "step8-secondaryparent": {
                    "legal_first_name": "Jane",
                    "last_name": "Secondary",
                },
            },
        )
        defaults.update(kwargs)
        application = self._create_application(**defaults)
        self._verify_browser_access(application)
        return application

    def test_swap_exchanges_step7_and_step8_data(self):
        app = self._app_with_both_parents()
        self.client.post(
            reverse(
                "apply_swap_parents", kwargs={"application_id": app.application_id}
            ),
            {"next": "7"},
        )
        app.refresh_from_db()
        self.assertEqual(app.data["step7-primaryparent"]["legal_first_name"], "Jane")
        self.assertEqual(app.data["step8-secondaryparent"]["legal_first_name"], "Joe")

    def test_swap_redirects_to_step7_by_default(self):
        app = self._app_with_both_parents()
        response = self.client.post(
            reverse(
                "apply_swap_parents", kwargs={"application_id": app.application_id}
            ),
            {"next": "7"},
        )
        self.assertRedirects(
            response,
            reverse("apply_step7", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_swap_redirects_to_step8_when_requested(self):
        app = self._app_with_both_parents()
        response = self.client.post(
            reverse(
                "apply_swap_parents", kwargs={"application_id": app.application_id}
            ),
            {"next": "8"},
        )
        self.assertRedirects(
            response,
            reverse("apply_step8", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_swap_twice_restores_original_data(self):
        app = self._app_with_both_parents()
        url = reverse(
            "apply_swap_parents", kwargs={"application_id": app.application_id}
        )
        self.client.post(url, {"next": "7"})
        self.client.post(url, {"next": "7"})
        app.refresh_from_db()
        self.assertEqual(app.data["step7-primaryparent"]["legal_first_name"], "Joe")
        self.assertEqual(app.data["step8-secondaryparent"]["legal_first_name"], "Jane")

    def test_swap_hydrates_from_student_record_when_steps_not_yet_saved(self):
        primary = Adult.objects.create(
            legal_first_name="Joe",
            last_name="Primary",
            personal_email="joe@example.com",
        )
        secondary = Adult.objects.create(
            legal_first_name="Jane",
            last_name="Secondary",
            personal_email="jane@example.com",
        )
        student = Student.objects.create(
            legal_first_name="Ada",
            last_name="Lovelace",
            primary_contact=primary,
            secondary_contact=secondary,
        )
        app = self._create_application(
            applicant_type=Application.Type.PARENT,
            email="joe@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={"step5-student": {"_existing_student_id": student.pk}},
        )
        self._verify_browser_access(app)
        self.client.post(
            reverse(
                "apply_swap_parents", kwargs={"application_id": app.application_id}
            ),
            {"next": "7"},
        )
        app.refresh_from_db()
        self.assertEqual(app.data["step7-primaryparent"]["legal_first_name"], "Jane")
        self.assertEqual(app.data["step8-secondaryparent"]["legal_first_name"], "Joe")

    def test_swap_requires_verified_email(self):
        app = self._create_application(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=7,
            data={
                "step7-primaryparent": {"legal_first_name": "Joe"},
                "step8-secondaryparent": {"legal_first_name": "Jane"},
            },
        )
        response = self.client.post(
            reverse(
                "apply_swap_parents", kwargs={"application_id": app.application_id}
            ),
            {"next": "7"},
        )
        self.assertRedirects(
            response,
            reverse("apply_step3", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )
        app.refresh_from_db()
        self.assertEqual(app.data["step7-primaryparent"]["legal_first_name"], "Joe")


class Step7SwapBoxVisibilityTests(TestCase):
    """Swap box on step 7 should appear when a secondary contact exists."""

    def setUp(self):
        today = timezone.localdate()
        self.program = Program.objects.create(
            name="Spring 2030",
            start_date=today + datetime.timedelta(days=60),
            end_date=today + datetime.timedelta(days=120),
            active=True,
        )
        self.primary = Adult.objects.create(
            legal_first_name="Joe",
            last_name="Primary",
            personal_email="joe@example.com",
        )
        self.secondary = Adult.objects.create(
            legal_first_name="Jane",
            last_name="Secondary",
            personal_email="jane@example.com",
        )
        self.student = Student.objects.create(
            legal_first_name="Ada",
            last_name="Lovelace",
            personal_email="ada@example.com",
            primary_contact=self.primary,
            secondary_contact=self.secondary,
        )

    def _app_with_existing_student(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="joe@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5-student": {"_existing_student_id": self.student.pk},
            },
        )
        verify_application_browser(self.client, app)
        return app

    def test_swap_box_shown_when_secondary_contact_exists_but_step8_not_saved(self):
        app = self._app_with_existing_student()
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Swap primary")
        self.assertContains(response, "Jane")
        self.assertContains(response, "Secondary")

    def test_swap_box_hidden_when_no_secondary_contact_and_no_step8(self):
        self.student.secondary_contact = None
        self.student.save()
        app = self._app_with_existing_student()
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Swap primary")

    def test_swap_box_shown_when_step7_already_saved_and_adult_has_secondary(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="joe@example.com",
            current_step=8,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5-student": {"_existing_student_id": self.student.pk},
                "step7-primaryparent": {
                    "legal_first_name": "Joe",
                    "last_name": "Primary",
                    "email": "joe@example.com",
                },
            },
        )
        verify_application_browser(self.client, app)
        response = self.client.get(
            reverse("apply_step7", kwargs={"application_id": app.application_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Swap primary")


class ResumeRedirectsToCurrentStepTests(TestCase):
    """Resume should land users on the right step 5/6/7/8/9."""

    def test_resume_to_step5(self):
        app = _verified(current_step=5)
        response = self.client.post(
            reverse("apply_resume"),
            {"application_id": app.application_id},
        )
        self.assertRedirects(
            response,
            reverse("apply_step5", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_resume_to_step6(self):
        app = _verified(current_step=6)
        response = self.client.post(
            reverse("apply_resume"),
            {"application_id": app.application_id},
        )
        self.assertRedirects(
            response,
            reverse("apply_step6", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )

    def test_resume_to_step9(self):
        app = _verified(current_step=9)
        response = self.client.post(
            reverse("apply_resume"),
            {"application_id": app.application_id},
        )
        self.assertRedirects(
            response,
            reverse("apply_step9", kwargs={"application_id": app.application_id}),
            fetch_redirect_response=False,
        )


class Step7AddressCopyTests(TestCase):
    def test_step7_has_student_address_in_context(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5-student": {
                    "address": "123 Main St",
                    "city": "Pittsburgh",
                    "state": "PA",
                    "zip_code": "15213",
                }
            },
        )
        verify_application_browser(self.client, app)
        url = reverse("apply_step7", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context.get("student_address"), "123 Main St")
        self.assertEqual(response.context.get("student_city"), "Pittsburgh")
        self.assertEqual(response.context.get("student_state"), "PA")
        self.assertEqual(response.context.get("student_zip_code"), "15213")

    def test_step8_has_student_address_in_context(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=8,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5-student": {
                    "address": "123 Main St",
                    "city": "Pittsburgh",
                    "state": "PA",
                    "zip_code": "15213",
                }
            },
        )
        verify_application_browser(self.client, app)
        url = reverse("apply_step8", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context.get("student_address"), "123 Main St")

    def test_step7_fallback_to_student_model(self):
        student = Student.objects.create(
            legal_first_name="Jane",
            last_name="Doe",
            personal_email="jane@example.com",
            address="456 Elm St",
            city="Pittsburgh",
            state="PA",
            zip_code="15201",
        )
        guardian = Adult.objects.create(
            personal_email="parent@example.com",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            adult=guardian,
            student=student,
            relationship_to_student="parent",
        )
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={"step5-student": {"_existing_student_id": student.pk}},
        )
        verify_application_browser(self.client, app)
        url = reverse("apply_step7", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context.get("student_address"), "456 Elm St")
        self.assertEqual(response.context.get("student_city"), "Pittsburgh")

    def test_step7_fallback_to_old_key(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={
                "step5": {
                    "address": "789 Pine St",
                    "city": "Cleveland",
                    "state": "OH",
                    "zip_code": "44101",
                }
            },
        )
        verify_application_browser(self.client, app)
        url = reverse("apply_step7", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context.get("student_address"), "789 Pine St")
        self.assertEqual(response.context.get("student_city"), "Cleveland")

    def test_button_not_rendered_when_address_missing(self):
        app = Application.objects.create(
            applicant_type=Application.Type.PARENT,
            email="parent@example.com",
            current_step=7,
            email_verified_at=timezone.now(),
            status=Application.Status.EMAIL_VERIFIED,
            data={},
        )
        verify_application_browser(self.client, app)
        url = reverse("apply_step7", kwargs={"application_id": app.application_id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Copy address from student")
        self.assertNotContains(response, "function copyStudentAddress")
