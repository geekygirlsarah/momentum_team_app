from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from audit.events import AuditEvent
from audit.models import AuditLog
from momentum.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.tests.factories import create_organization
from organizations.utils import get_organization_settings
from programs.utils.profile_rate_limit import get_profile_rate_limit_settings
from programs.views.portal_settings import PortalProfileRateLimitSettingsView


@override_settings(TESTING=True)
class ProfileRateLimitSettingsTests(TestCase):
    def setUp(self):
        self.alpha = create_organization(
            name="Alpha Profile Limits",
            subdomain="alpha-profile-limits",
            settings={"unrelated": {"keep": True}},
        )
        self.beta = create_organization(
            name="Beta Profile Limits",
            subdomain="beta-profile-limits",
            settings={"unrelated": {"keep": True}},
        )
        self.alpha_settings = OrganizationSettings.objects.get(organization=self.alpha)
        self.beta_settings = OrganizationSettings.objects.get(organization=self.beta)
        user_model = get_user_model()
        self.lead = user_model.objects.create_user(
            username="alpha-profile-lead",
            email="alpha-profile-lead@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=self.lead,
            organization=self.alpha,
            role="LeadMentor",
            is_active=True,
        )
        self.mentor = user_model.objects.create_user(
            username="alpha-profile-mentor",
            email="alpha-profile-mentor@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor,
            organization=self.alpha,
            role="Mentor",
            is_active=True,
        )
        self.alpha_host = "alpha-profile-limits.localhost"
        self.beta_host = "beta-profile-limits.localhost"
        scoped_login(
            self.client,
            self.lead,
            organization=self.alpha,
            host=self.alpha_host,
        )

    def post_settings(self, data, host=None):
        return self.client.post(
            reverse("portal_profile_rate_limit_settings"),
            data,
            HTTP_HOST=host or self.alpha_host,
        )

    def test_profile_access_tab_renders_bounded_tenant_settings(self):
        response = self.client.get(
            reverse("portal_settings"),
            {"tab": "profile_access"},
            HTTP_HOST=self.alpha_host,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Profile Access Protection")
        self.assertContains(response, "10 profile pages per 60 seconds")
        self.assertContains(response, "Save Profile Access Limits")

    def test_lead_mentor_updates_local_limits_and_change_is_audited(self):
        response = self.post_settings(
            {
                "profile_rate_limit_count": "5",
                "profile_rate_limit_window_seconds": "120",
            }
        )

        self.assertEqual(response.status_code, 302)
        self.alpha.refresh_from_db()
        self.beta_settings.refresh_from_db()
        self.alpha_settings.refresh_from_db()
        self.assertEqual(
            get_organization_settings(self.alpha)["profile_rate_limit_count"], 5
        )
        self.assertEqual(
            get_organization_settings(self.alpha)["profile_rate_limit_window_seconds"],
            120,
        )
        self.assertEqual(
            get_organization_settings(self.alpha)["unrelated"], {"keep": True}
        )
        self.assertEqual(self.alpha_settings.data["profile_rate_limit_count"], 5)
        self.assertEqual(
            self.alpha_settings.data["profile_rate_limit_window_seconds"], 120
        )
        self.assertEqual(self.beta_settings.data, {"unrelated": {"keep": True}})
        self.assertEqual(
            get_profile_rate_limit_settings(self.alpha),
            {"count": 5, "window_seconds": 120},
        )
        self.assertTrue(
            AuditLog.objects.filter(
                organization=self.alpha,
                event=AuditEvent.ORGANIZATION_UPDATED,
                resource_id=str(self.alpha.pk),
                notes="Updated organization profile access limits.",
                before={"count": 10, "window_seconds": 60},
                after={"count": 5, "window_seconds": 120},
            ).exists()
        )

    def test_unavailable_values_cannot_be_saved(self):
        response = self.post_settings(
            {
                "profile_rate_limit_count": "1000",
                "profile_rate_limit_window_seconds": "1",
            }
        )

        self.assertEqual(response.status_code, 302)
        self.alpha.refresh_from_db()
        self.alpha_settings.refresh_from_db()
        self.assertNotIn(
            "profile_rate_limit_count", get_organization_settings(self.alpha)
        )
        self.assertNotIn(
            "profile_rate_limit_window_seconds", get_organization_settings(self.alpha)
        )
        self.assertEqual(self.alpha_settings.data, {"unrelated": {"keep": True}})
        self.assertFalse(
            AuditLog.objects.filter(
                organization=self.alpha,
                event=AuditEvent.ORGANIZATION_UPDATED,
                notes="Updated organization profile access limits.",
            ).exists()
        )

    def test_non_lead_mentor_cannot_update_profile_limits(self):
        scoped_login(
            self.client,
            self.mentor,
            organization=self.alpha,
            host=self.alpha_host,
        )

        response = self.post_settings(
            {
                "profile_rate_limit_count": "5",
                "profile_rate_limit_window_seconds": "120",
            }
        )

        self.assertEqual(response.status_code, 302)
        self.alpha.refresh_from_db()
        self.assertNotIn(
            "profile_rate_limit_count", get_organization_settings(self.alpha)
        )

    def test_lead_mentor_cannot_update_another_organizations_limits(self):
        response = self.post_settings(
            {
                "profile_rate_limit_count": "5",
                "profile_rate_limit_window_seconds": "120",
            },
            host=self.beta_host,
        )

        self.assertEqual(response.status_code, 403)
        self.alpha.refresh_from_db()
        self.beta.refresh_from_db()
        self.assertNotIn(
            "profile_rate_limit_count", get_organization_settings(self.alpha)
        )
        self.assertNotIn(
            "profile_rate_limit_count", get_organization_settings(self.beta)
        )

    def test_settings_update_fails_closed_without_organization_context(self):
        superuser = get_user_model().objects.create_superuser(
            username="profile-limit-superuser",
            email="profile-limit-superuser@example.test",
        )
        request = RequestFactory().post(
            reverse("portal_profile_rate_limit_settings"),
            {
                "profile_rate_limit_count": "5",
                "profile_rate_limit_window_seconds": "120",
            },
        )
        request.user = superuser
        request.organization = None
        request.session = self.client.session

        with self.assertRaises(Http404):
            PortalProfileRateLimitSettingsView.as_view()(request)
