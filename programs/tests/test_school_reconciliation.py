from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from applications.models import Application, ApplicationStudentDraft
from audit.events import AuditEvent
from audit.models import AuditLog
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import NCESSchool, School, SchoolDistrict, Student


class SchoolReconciliationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.get(subdomain="gos")
        self.other = Organization.objects.create(name="Other", subdomain="other")
        self.user = User.objects.create_user(username="reconciliation-lead")
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="LeadMentor"
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.org,
            host="testserver",
            login_email=f"scoped-test-{self.user.pk}@andrew.cmu.edu",
        )
        self.district = SchoolDistrict.objects.create(
            organization=self.org, name="District"
        )
        self.school = School.objects.create(
            organization=self.org,
            name="Pittsburg H.S.",
            city="Pittsburgh",
            state="PA",
            district=self.district,
        )
        self.foreign = School.objects.create(organization=self.other, name="Foreign")
        self.catalog = NCESSchool.objects.create(
            catalog_id="123456789012",
            name="Pittsburgh HS",
            city="Pittsburgh",
            state="PA",
        )
        self.existing = NCESSchool.objects.create(
            catalog_id="123456789013", name="Existing"
        )
        self.student = Student.objects.create(
            organization=self.org,
            legal_first_name="Test",
            last_name="Student",
            school=self.school,
        )
        self.preserved = Student.objects.create(
            organization=self.org,
            legal_first_name="Existing",
            last_name="Student",
            school=self.school,
            nces_school=self.existing,
        )
        self.foreign_student = Student.objects.create(
            organization=self.other,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
        )
        self.application = Application.objects.create(
            organization=self.org, profile_workflow_version=1
        )
        self.draft = ApplicationStudentDraft.objects.create(
            organization=self.org,
            application=self.application,
            school_name=self.school.name,
            school_not_listed=True,
        )
        self.url = reverse("school_reconciliation")

    def preview(self, **overrides):
        data = {
            "action": "preview",
            "school": self.school.pk,
            "catalog": self.catalog.pk,
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_list_suggestions_search_and_confirmed_apply(self):
        response = self.client.get(self.url, {"school": self.school.pk})
        self.assertContains(response, self.school.name)
        self.assertNotContains(response, self.foreign.name)
        self.assertContains(response, self.catalog.name)
        school = next(s for s in response.context["schools"] if s.pk == self.school.pk)
        self.assertEqual(
            (school.student_count, school.eligible_count, school.draft_count), (2, 1, 1)
        )
        response = self.client.get(
            self.url, {"school": self.school.pk, "q": "Existing"}
        )
        self.assertContains(response, self.existing.name)
        response = self.preview(drafts=[self.draft.pk])
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)
        token = response.context["preview_token"]
        response = self.client.post(self.url, {"action": "apply", "token": token})
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.preserved.refresh_from_db()
        self.foreign_student.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(self.student.nces_school_id, self.catalog.pk)
        self.assertEqual(self.preserved.nces_school_id, self.existing.pk)
        self.assertIsNone(self.foreign_student.nces_school_id)
        self.assertEqual(self.draft.nces_school_id, self.catalog.pk)
        self.assertFalse(self.draft.school_not_listed)
        self.assertEqual(self.student.profile_revision, 2)
        self.assertEqual(self.draft.revision, 2)
        self.assertTrue(School.objects.filter(pk=self.school.pk).exists())
        self.assertTrue(SchoolDistrict.objects.filter(pk=self.district.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(event=AuditEvent.RECORD_UPDATED).exists()
        )
        self.assertNotEqual(
            self.client.post(self.url, {"action": "apply", "token": token}).status_code,
            302,
        )

    def test_selected_school_replaces_school_list(self):
        School.objects.create(organization=self.org, name="Another Legacy School")
        response = self.client.get(self.url, {"show_empty": "1"})
        self.assertContains(response, "Another Legacy School")
        self.assertNotContains(response, "All legacy schools")

        response = self.client.get(self.url, {"school": self.school.pk})
        self.assertContains(response, f"Review {self.school.name}")
        self.assertNotContains(response, "Another Legacy School")
        self.assertContains(response, "All legacy schools")
        self.assertContains(response, f'href="{self.url}"')

    def test_unused_schools_hidden_by_default_and_can_be_shown(self):
        empty = School.objects.create(organization=self.org, name="Unused school")
        draft_only = School.objects.create(
            organization=self.org, name="Draft-only school"
        )
        application = Application.objects.create(
            organization=self.org, profile_workflow_version=1
        )
        ApplicationStudentDraft.objects.create(
            organization=self.org, application=application, school_name=draft_only.name
        )
        Student.objects.create(
            organization=self.other,
            legal_first_name="Foreign",
            last_name="Student",
            school=empty,
        )
        response = self.client.get(self.url)
        self.assertNotContains(response, empty.name)
        self.assertContains(response, draft_only.name)
        self.assertContains(response, self.school.name)
        response = self.client.get(self.url, {"show_empty": "1"})
        self.assertContains(response, empty.name)
        self.assertContains(response, f"school={empty.pk}&amp;show_empty=1")
        response = self.client.get(self.url, {"school": empty.pk, "show_empty": "1"})
        self.assertContains(response, f'href="{self.url}?show_empty=1"')

    def test_review_and_preview_show_both_addresses_and_matching_guidance(self):
        self.school.street_address = "123 Legacy Road"
        self.school.zip_code = "15201"
        self.school.save(update_fields=["street_address", "zip_code"])
        self.catalog.street = "456 Catalog Avenue"
        self.catalog.zip_code = "15202"
        self.catalog.save(update_fields=["street", "zip_code"])
        response = self.client.get(self.url, {"school": self.school.pk})
        self.assertContains(response, "123 Legacy Road")
        self.assertContains(response, "456 Catalog Avenue")
        self.assertContains(response, "15201")
        self.assertContains(response, "15202")
        self.assertContains(response, "National database addresses may be outdated")
        response = self.preview()
        self.assertContains(response, "123 Legacy Road")
        self.assertContains(response, "456 Catalog Avenue")
        self.assertContains(response, "15201")
        self.assertContains(response, "15202")
        self.assertContains(response, "Legacy school")
        self.assertContains(response, "Selected national database school")
        self.assertContains(response, "National database addresses may be outdated")

    def test_draft_is_not_implicitly_updated(self):
        preview = self.preview()
        self.client.post(
            self.url, {"action": "apply", "token": preview.context["preview_token"]}
        )
        self.draft.refresh_from_db()
        self.assertIsNone(self.draft.nces_school_id)

    def test_homeschool_records_are_preserved(self):
        student = Student.objects.create(
            organization=self.org,
            legal_first_name="Home",
            last_name="Student",
            school=self.school,
            is_homeschooled=True,
        )
        app = Application.objects.create(
            organization=self.org, profile_workflow_version=1
        )
        draft = ApplicationStudentDraft.objects.create(
            organization=self.org,
            application=app,
            school_name=self.school.name,
            is_homeschooled=True,
        )
        self.assertEqual(self.preview(drafts=[draft.pk]).status_code, 400)
        preview = self.preview()
        self.client.post(
            self.url, {"action": "apply", "token": preview.context["preview_token"]}
        )
        student.refresh_from_db()
        draft.refresh_from_db()
        self.assertTrue(student.is_homeschooled)
        self.assertIsNone(student.nces_school_id)
        self.assertTrue(draft.is_homeschooled)
        self.assertIsNone(draft.nces_school_id)

    def test_preview_is_stale_if_homeschool_choice_changes(self):
        preview = self.preview()
        Student.objects.filter(pk=self.student.pk).update(is_homeschooled=True)
        response = self.client.post(
            self.url, {"action": "apply", "token": preview.context["preview_token"]}
        )
        self.assertEqual(response.status_code, 400)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_homeschooled)
        self.assertIsNone(self.student.nces_school_id)

    def test_stale_preview_and_forged_token_rejected(self):
        preview = self.preview(drafts=[self.draft.pk])
        self.student.school_name_other = "Changed"
        self.student.save(update_fields=["school_name_other"])
        response = self.client.post(
            self.url, {"action": "apply", "token": preview.context["preview_token"]}
        )
        self.assertEqual(response.status_code, 400)
        self.draft.refresh_from_db()
        self.assertIsNone(self.draft.nces_school_id)
        self.assertEqual(
            self.client.post(
                self.url, {"action": "apply", "token": "forged"}  # nosec B105
            ).status_code,
            400,
        )

    def test_cross_org_selection_is_rejected(self):
        response = self.preview(school=self.foreign.pk)
        self.assertEqual(response.status_code, 400)
        other_app = Application.objects.create(
            organization=self.other, profile_workflow_version=1
        )
        other_draft = ApplicationStudentDraft.objects.create(
            organization=self.other, application=other_app, school_name=self.school.name
        )
        self.assertEqual(self.preview(drafts=[other_draft.pk]).status_code, 400)

    def test_mentor_cannot_access_reconciliation(self):
        UserOrganizationMembership.objects.filter(user=self.user).update(role="Mentor")
        self.assertNotEqual(self.client.get(self.url).status_code, 200)
        self.assertNotEqual(self.preview().status_code, 200)

    def test_draft_changes_and_new_students_invalidate_preview(self):
        response = self.preview(drafts=[self.draft.pk])
        self.draft.school_name = "Different school"
        self.draft.save(update_fields=["school_name"])
        self.assertEqual(
            self.client.post(
                self.url,
                {"action": "apply", "token": response.context["preview_token"]},
            ).status_code,
            400,
        )
        response = self.preview()
        Student.objects.create(
            organization=self.org,
            legal_first_name="New",
            last_name="Student",
            school=self.school,
        )
        self.assertEqual(
            self.client.post(
                self.url,
                {"action": "apply", "token": response.context["preview_token"]},
            ).status_code,
            400,
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)

    def test_unlisted_student_and_legacy_application_are_preserved(self):
        self.student.school_name_other = "A different school"
        self.student.save(update_fields=["school_name_other"])
        legacy = Application.objects.create(
            organization=self.org, profile_workflow_version=0
        )
        legacy_draft = ApplicationStudentDraft.objects.create(
            organization=self.org,
            application=legacy,
            school_name=self.school.name,
        )
        page = self.client.get(self.url, {"school": self.school.pk})
        self.assertNotContains(page, legacy.application_id)
        self.assertEqual(self.preview(drafts=[legacy_draft.pk]).status_code, 400)
        response = self.preview(drafts=[self.draft.pk])
        self.client.post(
            self.url, {"action": "apply", "token": response.context["preview_token"]}
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)
        self.assertEqual(self.student.school_name_other, "A different school")
        legacy_draft.refresh_from_db()
        self.assertIsNone(legacy_draft.nces_school_id)

    def test_failed_audit_rolls_back_changes(self):
        response = self.preview(drafts=[self.draft.pk])
        with patch("programs.views.school_reconciliation.log_event", return_value=None):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    self.url,
                    {"action": "apply", "token": response.context["preview_token"]},
                )
        self.student.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)
        self.assertIsNone(self.draft.nces_school_id)

    def test_preview_cannot_be_applied_by_another_lead(self):
        response = self.preview()
        token = response.context["preview_token"]
        second = User.objects.create_user(username="another-lead")
        UserOrganizationMembership.objects.create(
            user=second, organization=self.org, role="LeadMentor"
        )
        scoped_login(
            self.client,
            second,
            organization=self.org,
            host="testserver",
            login_email=f"scoped-test-{second.pk}@andrew.cmu.edu",
        )
        self.assertEqual(
            self.client.post(self.url, {"action": "apply", "token": token}).status_code,
            400,
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)

    def test_catalog_change_invalidates_preview(self):
        response = self.preview()
        self.catalog.city = "Different City"
        self.catalog.save(update_fields=["city"])
        self.assertEqual(
            self.client.post(
                self.url,
                {"action": "apply", "token": response.context["preview_token"]},
            ).status_code,
            400,
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.nces_school_id)
