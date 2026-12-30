from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import BaseBackend
from django.template import Context, Template
from django.test import TestCase, override_settings

from organizations.models import Organization, UserOrganizationMembership
from programs.templatetags.permission_tags import prime_user_permissions


class AdditionalPermissionBackend(BaseBackend):
    def get_all_permissions(self, user_obj, obj=None):
        if user_obj.username == "template-permission-user":
            return {"custom_backend.allowed"}
        return set()


class UserRoleTemplateTagTests(TestCase):
    def test_user_role_tag_uses_request_organization(self):
        organization = Organization.objects.create(
            name="Template Role Tenant",
            slug="template-role-tenant",
            subdomain="template-role-tenant",
        )
        user = get_user_model().objects.create_user(username="template-role-lead")
        UserOrganizationMembership.objects.create(
            user=user,
            organization=organization,
            role="LeadMentor",
            is_active=True,
        )
        request = SimpleNamespace(organization=organization)
        template = Template(
            "{% load permission_tags %}{% user_role user as role %}{{ role }}"
        )

        role = template.render(Context({"request": request, "user": user}))

        self.assertEqual(role, "LeadMentor")

    @override_settings(
        AUTHENTICATION_BACKENDS=settings.AUTHENTICATION_BACKENDS
        + ("programs.tests.test_permission_tags.AdditionalPermissionBackend",)
    )
    def test_permission_priming_preserves_other_backend_permissions(self):
        user = get_user_model().objects.create_user(username="template-permission-user")

        prime_user_permissions(user, "Mentor")

        self.assertIn("custom_backend.allowed", user.get_all_permissions())
        self.assertTrue(user.has_perm("custom_backend.allowed"))
