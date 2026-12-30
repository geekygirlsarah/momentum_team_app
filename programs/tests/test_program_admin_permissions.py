from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Enrollment,
    Program,
    ProgramDocument,
    ProgramFeature,
    Student,
)


class ProgramAdminLeadPermissionTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Admin Alpha", subdomain="admin-alpha"
        )
        self.beta = Organization.objects.create(
            name="Admin Beta", subdomain="admin-beta"
        )
        update_organization_settings(
            self.alpha,
            {
                "org_account_enabled": True,
                "org_email_domain": "example.test",
            },
        )
        self.alpha_program = Program.objects.create(
            organization=self.alpha, name="Alpha Program"
        )
        self.beta_program = Program.objects.create(
            organization=self.beta, name="Beta Program"
        )
        self.alpha_feature = ProgramFeature.objects.create(
            organization=self.alpha, key="outreach", name="Alpha Outreach"
        )
        self.beta_feature = ProgramFeature.objects.create(
            organization=self.beta, key="outreach", name="Beta Outreach"
        )
        self.alpha_program.features.add(self.alpha_feature)
        self.beta_program.features.add(self.beta_feature)
        self.beta_document = ProgramDocument.objects.create(
            program=self.beta_program,
            name="Beta Private Document",
            file="blank-beta-document.pdf",
        )
        self.lead = get_user_model().objects.create_user(
            username="admin-alpha-lead",
            password="password123",
            email="admin-alpha-lead@example.test",
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=self.lead, organization=self.alpha, role="LeadMentor", is_active=True
        )
        self.alpha_host = "admin-alpha.localhost"
        scoped_login(
            self.client,
            self.lead,
            organization=self.alpha,
            host=self.alpha_host,
            login_email=self.lead.email,
        )

    def tenant_get(self, path):
        return self.client.get(path, HTTP_HOST=self.alpha_host)

    def tenant_post(self, path, data=None):
        return self.client.post(path, data or {}, HTTP_HOST=self.alpha_host)

    def test_membership_only_lead_can_open_program_create_and_edit_forms(self):
        create_response = self.tenant_get(reverse("program_create"))
        edit_response = self.tenant_get(
            reverse("program_edit", args=[self.alpha_program.pk])
        )

        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(edit_response.status_code, 200)

    def test_program_create_and_edit_offer_only_the_current_teams_features(self):
        for path in (
            reverse("program_create"),
            reverse("program_edit", args=[self.alpha_program.pk]),
        ):
            with self.subTest(path=path):
                response = self.tenant_get(path)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Alpha Outreach")
                self.assertNotContains(response, "Beta Outreach")
                self.assertQuerySetEqual(
                    response.context["form"].fields["features"].queryset,
                    [self.alpha_feature],
                )

    def test_program_create_and_edit_accept_local_features(self):
        response = self.tenant_post(
            reverse("program_create"),
            {
                "name": "New Alpha Program",
                "active": "on",
                "features": [self.alpha_feature.pk],
            },
        )

        self.assertEqual(response.status_code, 302)
        created = Program.objects.get(organization=self.alpha, name="New Alpha Program")
        self.assertQuerySetEqual(created.features.all(), [self.alpha_feature])
        response = self.tenant_post(
            reverse("program_edit", args=[created.pk]),
            {
                "name": "Edited Alpha Program",
                "active": "on",
                "features": [self.alpha_feature.pk],
            },
        )
        self.assertEqual(response.status_code, 302)
        created.refresh_from_db()
        self.assertEqual(created.name, "Edited Alpha Program")
        self.assertEqual(created.organization_id, self.alpha.pk)
        self.assertQuerySetEqual(created.features.all(), [self.alpha_feature])
        self.assertQuerySetEqual(self.beta_program.features.all(), [self.beta_feature])

    def test_program_create_and_edit_reject_foreign_feature_ids_atomically(self):
        for path in (
            reverse("program_create"),
            reverse("program_edit", args=[self.alpha_program.pk]),
        ):
            with self.subTest(path=path):
                response = self.tenant_post(
                    path,
                    {
                        "name": "Forged Feature Program",
                        "active": "on",
                        "features": [self.alpha_feature.pk, self.beta_feature.pk],
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn("features", response.context["form"].errors)
                self.assertNotContains(response, "Beta Outreach")
                self.assertFalse(
                    Program.objects.filter(name="Forged Feature Program").exists()
                )
                self.alpha_program.refresh_from_db()
                self.assertEqual(self.alpha_program.name, "Alpha Program")
                self.assertQuerySetEqual(
                    self.alpha_program.features.all(), [self.alpha_feature]
                )
                self.assertQuerySetEqual(
                    self.beta_program.features.all(), [self.beta_feature]
                )

    def test_program_create_and_edit_deny_non_lead_and_foreign_host(self):
        membership = UserOrganizationMembership.objects.get(
            user=self.lead, organization=self.alpha
        )
        membership.role = "Mentor"
        membership.save(update_fields=["role"])
        for path in (
            reverse("program_create"),
            reverse("program_edit", args=[self.alpha_program.pk]),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.tenant_get(path).status_code, 403)
                self.assertEqual(
                    self.tenant_post(
                        path, {"name": "Unauthorized Program", "active": "on"}
                    ).status_code,
                    403,
                )
        membership.role = "LeadMentor"
        membership.save(update_fields=["role"])
        response = self.client.post(
            reverse("program_create"),
            {"name": "Foreign Host Program", "active": "on"},
            HTTP_HOST="admin-beta.localhost",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            Program.objects.filter(
                name__in=["Unauthorized Program", "Foreign Host Program"]
            ).exists()
        )

    def test_foreign_program_cannot_be_edited_with_local_feature_ids(self):
        response = self.tenant_post(
            reverse("program_edit", args=[self.beta_program.pk]),
            {
                "name": "Changed Foreign Program",
                "active": "on",
                "features": [self.alpha_feature.pk],
            },
        )

        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.beta_program.refresh_from_db()
        self.assertEqual(self.beta_program.name, "Beta Program")
        self.assertQuerySetEqual(self.beta_program.features.all(), [self.beta_feature])

    def test_membership_only_lead_can_open_local_document_create_form(self):
        response = self.tenant_get(
            reverse("program_document_create", args=[self.alpha_program.pk])
        )

        self.assertEqual(response.status_code, 200)

    def test_membership_only_lead_can_open_individual_create_forms(self):
        for route in (
            "student_create",
            "adult_create",
            "mentor_create",
            "parent_create",
        ):
            with self.subTest(route=route):
                response = self.tenant_get(reverse(route))
                self.assertEqual(response.status_code, 200)

    def test_membership_only_lead_can_open_local_school_management_forms(self):
        for route in ("school_create", "school_district_create"):
            with self.subTest(route=route):
                response = self.tenant_get(reverse(route))
                self.assertEqual(response.status_code, 200)

        schools = self.tenant_get(reverse("school_list"))
        districts = self.tenant_get(reverse("school_district_list"))
        self.assertContains(schools, "Add School")
        self.assertContains(schools, "Merge Schools")
        self.assertContains(districts, "Add District")

    def test_program_student_add_rejects_foreign_student_id(self):
        foreign_student = Student.objects.create(
            organization=self.beta,
            legal_first_name="Foreign",
            last_name="Student",
        )

        response = self.tenant_post(
            reverse("program_student_add", args=[self.alpha_program.pk]),
            {"student": foreign_student.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Enrollment.objects.filter(
                student=foreign_student, program=self.alpha_program
            ).exists()
        )

    def test_quick_created_student_and_enrollment_belong_to_current_tenant(self):
        response = self.tenant_post(
            reverse("program_student_quick_create", args=[self.alpha_program.pk]),
            {"preferred_first_name": "Quick", "last_name": "Student"},
        )

        self.assertEqual(response.status_code, 302)
        student = Student.objects.get(preferred_first_name="Quick")
        self.assertEqual(student.organization, self.alpha)
        self.assertTrue(
            Enrollment.objects.filter(
                student=student, program=self.alpha_program, organization=self.alpha
            ).exists()
        )

    def test_foreign_program_and_document_management_are_not_visible(self):
        paths = (
            reverse("program_edit", args=[self.beta_program.pk]),
            reverse("program_document_create", args=[self.beta_program.pk]),
            reverse(
                "program_document_edit",
                args=[self.beta_program.pk, self.beta_document.pk],
            ),
            reverse(
                "program_document_delete",
                args=[self.beta_program.pk, self.beta_document.pk],
            ),
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.tenant_get(path)
                self.assertNotEqual(response.status_code, 200)
                self.assertNotIn(b"Beta Private Document", response.content)
