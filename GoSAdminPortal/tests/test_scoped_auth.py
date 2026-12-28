from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import ScopedAuthTestMixin, scoped_login
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    SESSION_BINDING_KEY,
    _eligible_ownership,
    _eligible_tenant_session,
)


@override_settings(
    ALLOWED_HOSTS=[".momentumteam.app"],
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    SCOPED_AUTH_ROUTES_ENABLED=True,
)
class ScopedAuthTestHelperTests(ScopedAuthTestMixin, TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Helper Alpha", slug="helper-alpha", subdomain="helper-alpha"
        )
        self.other_organization = Organization.objects.create(
            name="Helper Beta", slug="helper-beta", subdomain="helper-beta"
        )
        self.user = get_user_model().objects.create_user(username="helper-member")
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )

    def test_scoped_login_creates_verified_ownership_and_binds_tenant_host(self):
        ownership = scoped_login(self.client, self.user)

        self.assertEqual(ownership.organization, self.organization)
        self.assertEqual(
            ownership.login_email, f"test-user-{self.user.pk}@example.test"
        )
        self.assertIsNotNone(ownership.login_email_verified_at)
        self.assertEqual(
            self.client.defaults["HTTP_HOST"], "helper-alpha.momentumteam.app"
        )
        self.assertEqual(
            self.client.session[SESSION_BINDING_KEY]["organization_id"],
            self.organization.pk,
        )

        eligible_session = _eligible_tenant_session(self.user, self.organization.pk)
        self.assertIsNotNone(eligible_session)
        ownership_identity = _eligible_ownership(self.user, self.organization.pk, False)
        self.assertEqual(
            eligible_session[0],
            ownership_identity,
        )
        self.assertEqual(eligible_session[1], ("Mentor",))

    def test_platform_login_binds_platform_host_and_ownership(self):
        self.login_as(self.user)
        admin = get_user_model().objects.create_superuser(username="helper-admin")

        ownership = scoped_login(self.client, admin, platform=True)

        self.assertIsNone(ownership.organization_id)
        self.assertIsNotNone(ownership.login_email_verified_at)
        self.assertEqual(self.client.defaults["HTTP_HOST"], "momentumteam.app")
        self.assertIsNone(self.client.session[SESSION_BINDING_KEY]["organization_id"])

    def test_session_bound_to_one_organization_is_refused_on_another_host(self):
        self.login_as(self.user)

        response = self.client.get(
            "/profile/", HTTP_HOST="helper-beta.momentumteam.app"
        )

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Sign out and", status_code=403)
        self.assertNotEqual(self.organization.pk, self.other_organization.pk)

    def test_tenant_login_does_not_accept_a_superuser(self):
        admin = get_user_model().objects.create_superuser(username="tenant-superuser")
        AccountOwnership.objects.create(
            user=admin,
            organization=self.organization,
            login_email="tenant-admin@example.test",
            login_email_key="tenant-admin@example.test",
            login_email_verified_at=timezone.now(),
        )

        with self.assertRaisesMessage(
            PermissionDenied, "Account is not eligible for this host."
        ):
            scoped_login(
                self.client,
                admin,
                organization=self.organization,
                host="helper-alpha.momentumteam.app",
            )
