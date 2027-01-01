from django.contrib import admin
from django.contrib.admin.utils import flatten_fieldsets
from django.test import SimpleTestCase

from applications.models import Application


class ApplicationAdminTests(SimpleTestCase):
    def test_ownership_and_progress_are_visible_but_not_editable(self):
        model_admin = admin.site._registry[Application]
        for field in ("organization", "applicant_progress_at", "superseded_at"):
            with self.subTest(field=field):
                self.assertIn(field, flatten_fieldsets(model_admin.fieldsets))
                self.assertIn(field, model_admin.readonly_fields)
