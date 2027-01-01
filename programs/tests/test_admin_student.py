from django.contrib.admin.sites import AdminSite
from django.contrib.admin.utils import flatten_fieldsets
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.admin import StudentAdmin
from programs.models import Adult, NCESSchool, School, Student


class StudentAdminFormTests(TestCase):
    @override_settings(MOMENTUM_ROOT_DOMAIN="example.test", ALLOWED_HOSTS=["*"])
    def test_student_admin_add_and_change_pages_render(self):
        user = get_user_model().objects.create_superuser(
            username="student-admin", email="student-admin@example.test"
        )
        school = School.objects.create(name="Legacy School")
        student = Student.objects.create(
            legal_first_name="Alex", last_name="Morgan", school=school
        )
        scoped_login(self.client, user, platform=True)

        self.assertEqual(
            self.client.get("/admin/programs/student/add/").status_code, 200
        )
        response = self.client.get(f"/admin/programs/student/{student.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, school.name)
        self.assertContains(response, "Legacy school")

    @override_settings(MOMENTUM_ROOT_DOMAIN="example.test", ALLOWED_HOSTS=["*"])
    def test_admin_can_search_the_read_only_school_catalog(self):
        user = get_user_model().objects.create_superuser(
            username="school-admin", email="school-admin@example.test"
        )
        school = NCESSchool.objects.create(
            catalog_id="123456789012", name="Example School"
        )
        scoped_login(self.client, user, platform=True)

        response = self.client.get(
            "/admin/programs/ncesschool/",
            {"q": "Example School"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, school.name)
        response = self.client.get(
            "/admin/autocomplete/",
            {
                "app_label": "programs",
                "model_name": "student",
                "field_name": "nces_school",
                "term": "Example School",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["id"], school.pk)

    def test_student_admin_preserves_reconciled_school_links(self):
        school = NCESSchool.objects.create(
            catalog_id="123456789012", name="Example School"
        )
        legacy_school = School.objects.create(name="Legacy School")
        student = Student.objects.create(
            legal_first_name="Alex",
            last_name="Morgan",
            school=legacy_school,
            nces_school=school,
        )
        model_admin = StudentAdmin(Student, AdminSite())
        self.assertIn("nces_school", flatten_fieldsets(model_admin.fieldsets))
        self.assertIn("school_name_other", flatten_fieldsets(model_admin.fieldsets))
        form_class = model_admin.get_form(request=None)
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
                "school": legacy_school.pk,
                "nces_school": school.pk,
            },
            instance=student,
        )
        self.assertIn("school", form.fields)
        self.assertIn("nces_school", form.fields)
        self.assertIn("school_name_other", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        student.refresh_from_db()
        self.assertEqual(student.nces_school, school)
        self.assertEqual(student.school, legacy_school)

    def test_changing_legacy_school_preserves_omitted_catalog_match(self):
        catalog = NCESSchool.objects.create(
            catalog_id="123456789012", name="Catalog School"
        )
        old_school = School.objects.create(name="Old School")
        new_school = School.objects.create(name="New School")
        student = Student.objects.create(
            legal_first_name="Alex",
            last_name="Morgan",
            school=old_school,
            nces_school=catalog,
        )
        form_class = StudentAdmin(Student, AdminSite()).get_form(request=None)
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
                "school": new_school.pk,
            },
            instance=student,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        student.refresh_from_db()
        self.assertEqual(student.school, new_school)
        self.assertEqual(student.nces_school, catalog)

    def test_student_admin_rejects_another_organizations_school(self):
        student = Student.objects.create(legal_first_name="Alex", last_name="Morgan")
        local_school = School.objects.create(
            name="Local School", organization=student.organization
        )
        other = Organization.objects.create(name="Other", subdomain="other-school")
        foreign_school = School.objects.create(
            name="Foreign School", organization=other
        )
        form_class = StudentAdmin(Student, AdminSite()).get_form(request=None)
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
                "school": foreign_school.pk,
            },
            instance=student,
        )
        self.assertIn(local_school, form.fields["school"].queryset)
        self.assertNotIn(foreign_school, form.fields["school"].queryset)
        self.assertFalse(form.is_valid())
        self.assertIn("school", form.errors)

    def test_admin_can_clear_unlisted_name_without_clearing_legacy_school(self):
        legacy = School.objects.create(name="Legacy School")
        student = Student.objects.create(
            legal_first_name="Alex",
            last_name="Morgan",
            school=legacy,
            school_name_other="Unlisted School",
        )
        form_class = StudentAdmin(Student, AdminSite()).get_form(request=None)
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
                "school": legacy.pk,
                "school_name_other": "",
            },
            instance=student,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        student.refresh_from_db()
        self.assertEqual(student.school, legacy)
        self.assertFalse(student.school_name_other)

    @override_settings(MOMENTUM_ROOT_DOMAIN="example.test", ALLOWED_HOSTS=["*"])
    def test_admin_can_prepare_student_for_school_reconciliation(self):
        user = get_user_model().objects.create_superuser(
            username="school-edit-admin", email="school-edit-admin@example.test"
        )
        catalog = NCESSchool.objects.create(
            catalog_id="123456789012", name="Catalog School"
        )
        legacy = School.objects.create(name="Legacy School")
        other = Organization.objects.create(name="Other", subdomain="other-team")
        foreign = School.objects.create(name="Foreign School", organization=other)
        student = Student.objects.create(
            legal_first_name="Alex",
            last_name="Morgan",
            nces_school=catalog,
        )
        parent = Adult.objects.create(
            organization=student.organization,
            legal_first_name="Taylor",
            last_name="Guardian",
            is_parent=True,
        )
        student.primary_contact = parent
        student.save()
        scoped_login(self.client, user, platform=True)
        url = f"/admin/programs/student/{student.pk}/change/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, foreign.name)
        data = {
            "legal_first_name": "Alex",
            "last_name": "Morgan",
            "date_of_birth": "2012-05-05",
            "school": legacy.pk,
            "nces_school": "",
            "school_name_other": "",
        }
        for inline in response.context["inline_admin_formsets"]:
            prefix = inline.formset.prefix
            data[f"{prefix}-TOTAL_FORMS"] = "0"
            data[f"{prefix}-INITIAL_FORMS"] = "0"
        data["school"] = foreign.pk
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("school", response.context["adminform"].form.errors)
        student.refresh_from_db()
        self.assertEqual(student.nces_school, catalog)
        self.assertIsNone(student.school)

        data["school"] = legacy.pk
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        student.refresh_from_db()
        self.assertEqual(student.school, legacy)
        self.assertIsNone(student.nces_school)
        self.assertFalse(student.school_name_other)
        self.assertEqual(student.primary_contact, parent)
        self.assertIn(parent, student.adults.all())

        mentor = get_user_model().objects.create_user(username="school-review-mentor")
        UserOrganizationMembership.objects.create(
            user=mentor, organization=student.organization, role="LeadMentor"
        )
        tenant_client = Client()
        scoped_login(
            tenant_client,
            mentor,
            organization=student.organization,
            host="testserver",
            login_email=f"scoped-test-{mentor.pk}@andrew.cmu.edu",
        )
        response = tenant_client.post(
            reverse("school_reconciliation"),
            {"action": "preview", "school": legacy.pk, "catalog": catalog.pk},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(student, response.context["eligible"])

    def test_student_admin_get_form_does_not_reference_unknown_fields(self):
        # Create a minimal student instance (not strictly needed for get_form)
        Student.objects.create(legal_first_name="Alex", last_name="Morgan")

        site = AdminSite()
        admin = StudentAdmin(Student, site)

        # This should not raise FieldError due to non-existent fields
        form_class = admin.get_form(request=None)

        # Sanity check: some known fields are present
        self.assertIn("preferred_first_name", form_class.base_fields)
        self.assertIn("last_name", form_class.base_fields)

    def test_student_admin_form_includes_user_field(self):
        Student.objects.create(legal_first_name="Alex", last_name="Morgan")
        site = AdminSite()
        admin = StudentAdmin(Student, site)
        form_class = admin.get_form(request=None)
        self.assertIn("user", form_class.base_fields)

    def test_student_admin_form_preserves_link_when_user_not_submitted(self):
        """When the admin form is instantiated without submitting the 'user'
        field (e.g. a custom admin flow), the existing link must be kept."""
        User = get_user_model()
        user = User.objects.create_user(username="linked", password="x")  # nosec B106
        student = Student.objects.create(
            legal_first_name="Alex", last_name="Morgan", user=user
        )
        site = AdminSite()
        admin = StudentAdmin(Student, site)
        form_class = admin.get_form(request=None)
        # POST data omits 'user' entirely — simulating an admin flow
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
            },
            instance=student,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        student.refresh_from_db()
        self.assertEqual(student.user, user)

    def test_student_admin_form_allows_changing_user_link(self):
        """An admin who deliberately submits a different user should update the link."""
        User = get_user_model()
        user_a = User.objects.create_user(username="a", password="x")  # nosec B106
        user_b = User.objects.create_user(username="b", password="x")  # nosec B106
        student = Student.objects.create(
            legal_first_name="Alex", last_name="Morgan", user=user_a
        )
        site = AdminSite()
        admin = StudentAdmin(Student, site)
        form_class = admin.get_form(request=None)
        form = form_class(
            data={
                "legal_first_name": "Alex",
                "last_name": "Morgan",
                "date_of_birth": "2012-05-05",
                "user": str(user_b.pk),
            },
            instance=student,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        student.refresh_from_db()
        self.assertEqual(student.user, user_b)
