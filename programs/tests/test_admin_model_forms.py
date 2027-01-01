from types import SimpleNamespace

from django.contrib import admin
from django.test import RequestFactory, TestCase

from organizations.models import Organization
from programs.models import (
    Adult,
    MentorOnboardingStep,
    Program,
    ProgramFeature,
    RaceEthnicity,
    Team,
)


class AdminModelFormTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Admin Forms", subdomain="admin-forms"
        )
        self.other_organization = Organization.objects.create(
            name="Other Admin Forms", subdomain="other-admin-forms"
        )
        self.request = RequestFactory().get("/admin/")
        self.request.user = SimpleNamespace(
            is_authenticated=True, is_active=True, is_superuser=True
        )

    def test_program_form_requires_organization_and_scopes_features(self):
        local = ProgramFeature.objects.create(
            organization=self.organization, key="local", name="Local"
        )
        foreign = ProgramFeature.objects.create(
            organization=self.other_organization, key="foreign", name="Foreign"
        )
        model_admin = admin.site._registry[Program]
        form_class = model_admin.get_form(self.request)
        form = form_class(
            data={
                "organization": self.organization.pk,
                "name": "Program",
                "features": [local.pk, foreign.pk],
            }
        )

        self.assertIn("organization", form.fields)
        self.assertQuerySetEqual(form.fields["features"].queryset, [local])
        self.assertFalse(form.is_valid())
        self.assertIn("features", form.errors)

        form = form_class(
            data={
                "organization": self.organization.pk,
                "name": "Program",
                "features": [local.pk],
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        program = form.save()
        self.assertEqual(program.organization, self.organization)
        self.assertQuerySetEqual(program.features.all(), [local])

    def test_existing_program_organization_cannot_be_changed(self):
        program = Program.objects.create(
            organization=self.organization, name="Existing"
        )
        foreign = ProgramFeature.objects.create(
            organization=self.other_organization, key="foreign", name="Foreign"
        )
        model_admin = admin.site._registry[Program]
        form_class = model_admin.get_form(self.request, program)
        form = form_class(
            data={
                "organization": self.other_organization.pk,
                "name": "Updated",
            },
            instance=program,
        )
        self.assertNotIn("organization", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().organization, self.organization)
        form = form_class(
            data={"name": "Updated", "features": [foreign.pk]}, instance=program
        )
        self.assertFalse(form.is_valid())
        self.assertIn("features", form.errors)

    def test_invalid_organization_does_not_expose_feature_choices(self):
        form_class = admin.site._registry[Program].get_form(self.request)
        for value in ("invalid", "99999999999999999999999"):
            with self.subTest(value=value):
                form = form_class(data={"organization": value, "name": "Program"})
                self.assertFalse(form.fields["features"].queryset.exists())
                self.assertFalse(form.is_valid())

    def test_new_admins_keep_organization_fixed_after_creation(self):
        for model in (Team, RaceEthnicity, MentorOnboardingStep):
            with self.subTest(model=model):
                model_admin = admin.site._registry[model]
                self.assertIn(
                    "organization", model_admin.get_form(self.request).base_fields
                )
                self.assertIn(
                    "organization",
                    model_admin.get_readonly_fields(self.request, model()),
                )
                self.assertFalse(model_admin.has_delete_permission(self.request))

    def test_adult_admin_exposes_current_contact_and_platform_fields(self):
        form = admin.site._registry[Adult].get_form(self.request)
        for field in ("address", "city", "state", "zip_code", "on_canvas"):
            with self.subTest(field=field):
                self.assertIn(field, form.base_fields)
