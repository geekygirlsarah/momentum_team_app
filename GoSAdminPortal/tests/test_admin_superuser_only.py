from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory, TestCase

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import UserOrganizationMembership
from organizations.utils import get_default_organization

TARGET_APP_LABELS = {
    "applications",
    "attendance",
    "badges",
    "calendar_feeds",
    "orders",
    "organizations",
    "outreach",
    "programs",
}
PLATFORM_ROOT_ONLY_MODEL_LABELS = {"programs.emaildeliveryevent"}


class AdminSuperuserOnlyTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(
            username="staff-admin",
            email="staff-admin@example.test",
            is_staff=True,
        )
        self.superuser = User.objects.create_superuser(
            username="platform-admin",
            email="platform-admin@example.test",
        )
        self.organization = get_default_organization()
        self.request = RequestFactory().get("/admin/")
        self.admin_models = [
            (model, model_admin)
            for model, model_admin in admin.site._registry.items()
            if model._meta.app_label in TARGET_APP_LABELS
            and model._meta.label_lower not in PLATFORM_ROOT_ONLY_MODEL_LABELS
        ]

    def test_all_targeted_apps_have_registered_admin_models(self):
        registered_app_labels = {
            model._meta.app_label for model, _ in self.admin_models
        }

        self.assertEqual(registered_app_labels, TARGET_APP_LABELS)

    def test_staff_with_all_model_permissions_is_denied_everywhere(self):
        content_type_ids = [
            ContentType.objects.get_for_model(model).pk
            for model, _ in self.admin_models
        ]
        permissions = Permission.objects.filter(content_type_id__in=content_type_ids)
        self.staff.user_permissions.add(*permissions)
        self.request.user = self.staff

        for model, model_admin in self.admin_models:
            with self.subTest(model=model._meta.label):
                self.assertFalse(model_admin.has_module_permission(self.request))
                self.assertFalse(model_admin.has_view_permission(self.request))
                self.assertFalse(model_admin.has_add_permission(self.request))
                self.assertFalse(model_admin.has_change_permission(self.request))
                self.assertFalse(model_admin.has_delete_permission(self.request))

    def test_superusers_keep_admin_access(self):
        self.request.user = self.superuser

        for model, model_admin in self.admin_models:
            with self.subTest(model=model._meta.label):
                self.assertTrue(model_admin.has_module_permission(self.request))
                self.assertTrue(model_admin.has_view_permission(self.request))
                self.assertTrue(model_admin.has_add_permission(self.request))
                self.assertTrue(model_admin.has_change_permission(self.request))
                self.assertTrue(model_admin.has_delete_permission(self.request))

    def test_staff_with_user_management_permissions_cannot_access_builtin_admin(self):
        user_content_type = ContentType.objects.get_for_model(get_user_model())
        self.staff.user_permissions.add(
            *Permission.objects.filter(content_type=user_content_type)
        )
        UserOrganizationMembership.objects.create(
            user=self.staff, organization=self.organization, role="Staff"
        )
        scoped_login(
            self.client,
            self.staff,
            organization=self.organization,
            host="testserver",
        )

        response = self.client.get("/admin/auth/user/")

        self.assertEqual(response.status_code, 404)

    def test_superusers_keep_builtin_user_admin_access(self):
        scoped_login(self.client, self.superuser, platform=True)

        response = self.client.get("/admin/auth/user/")

        self.assertEqual(response.status_code, 200)
