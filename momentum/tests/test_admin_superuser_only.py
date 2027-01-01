from types import SimpleNamespace

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from django.contrib.contenttypes.models import ContentType
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from momentum.middleware import AdminSuperuserOnlyMiddleware
from momentum.test_runner import get_default_organization
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership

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
READ_ONLY_MODEL_LABELS = {"programs.ncesschool"}
NON_DELETABLE_MODEL_LABELS = {
    "programs.mentoronboardingstep",
    "programs.raceethnicity",
    "programs.team",
}


def admin_guard_response(request):
    return HttpResponse()


@override_settings(MOMENTUM_ROOT_DOMAIN="example.test", ALLOWED_HOSTS=["*"])
class AdminRootHostGuardTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = AdminSuperuserOnlyMiddleware(admin_guard_response)

    def test_only_configured_root_reaches_admin_for_anonymous_users(self):
        for host, expected in (
            ("example.test", 200),
            ("EXAMPLE.TEST:8000", 200),
            ("example.test.", 200),
            ("team.example.test", 404),
            ("customer.example.org", 404),
            ("www.example.test", 404),
            ("momentumteam.app", 404),
            ("localhost", 404),
        ):
            for path in ("/admin", "/admin/", "/admin/login/", "/admin/auth/user/"):
                with self.subTest(host=host, path=path):
                    request = self.factory.get(path, HTTP_HOST=host)
                    request.user = AnonymousUser()
                    request._is_platform_domain = True
                    self.assertEqual(self.middleware(request).status_code, expected)

    @override_settings(MOMENTUM_ROOT_DOMAIN="")
    def test_empty_root_configuration_fails_closed(self):
        request = self.factory.get("/admin/", HTTP_HOST="example.test")
        request.user = AnonymousUser()
        self.assertEqual(self.middleware(request).status_code, 404)

    def test_unrelated_paths_are_unaffected(self):
        request = self.factory.get("/admin-tools/", HTTP_HOST="team.example.test")
        request.user = AnonymousUser()
        self.assertEqual(self.middleware(request).status_code, 200)

    def test_only_active_superusers_pass_on_root(self):
        for active, superuser, expected in (
            (True, True, 200),
            (True, False, 404),
            (False, True, 404),
        ):
            with self.subTest(active=active, superuser=superuser):
                request = self.factory.get("/admin/", HTTP_HOST="example.test")
                request.user = SimpleNamespace(
                    is_authenticated=True, is_active=active, is_superuser=superuser
                )
                self.assertEqual(self.middleware(request).status_code, expected)


@override_settings(MOMENTUM_ROOT_DOMAIN="example.test", ALLOWED_HOSTS=["*"])
class AdminRootHostIntegrationTests(TestCase):
    def setUp(self):
        self.superuser = get_user_model().objects.create_superuser(
            username="root-host-admin", email="root-host-admin@example.test"
        )
        self.organization = Organization.objects.create(
            name="Admin Host Team", subdomain="admin-host-team"
        )

    def test_root_superuser_can_use_admin_with_scoped_login(self):
        scoped_login(self.client, self.superuser, platform=True)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 200)

    def test_non_root_hosts_cannot_reach_admin_login(self):
        for scoped in (True, False):
            with override_settings(SCOPED_AUTH_ROUTES_ENABLED=scoped):
                for host in ("admin-host-team.example.test", "www.example.test"):
                    for method in (self.client.get, self.client.post):
                        with self.subTest(scoped=scoped, host=host, method=method):
                            response = method("/admin/login/", HTTP_HOST=host)
                            self.assertEqual(response.status_code, 404)

    def test_scoped_superuser_is_denied_on_www_host(self):
        scoped_login(
            self.client, self.superuser, platform=True, host="www.example.test"
        )
        for path in ("/admin/", "/admin/login/", "/admin/auth/user/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=False)
    def test_unscoped_superuser_is_denied_on_tenant_host(self):
        self.client.force_login(self.superuser)
        response = self.client.get("/admin", HTTP_HOST="admin-host-team.example.test")
        self.assertRedirects(
            response, "/admin/", status_code=301, fetch_redirect_response=False
        )
        for path in ("/admin/", "/admin/auth/user/"):
            with self.subTest(path=path):
                response = self.client.get(
                    path, HTTP_HOST="admin-host-team.example.test"
                )
                self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self.client.get("/admin/", HTTP_HOST="example.test").status_code, 200
        )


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
                can_modify = model._meta.label_lower not in READ_ONLY_MODEL_LABELS
                self.assertEqual(
                    model_admin.has_add_permission(self.request), can_modify
                )
                self.assertEqual(
                    model_admin.has_change_permission(self.request), can_modify
                )
                self.assertEqual(
                    model_admin.has_delete_permission(self.request),
                    can_modify
                    and model._meta.label_lower not in NON_DELETABLE_MODEL_LABELS,
                )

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
