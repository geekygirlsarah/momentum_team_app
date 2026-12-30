from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog
from momentum.tests.scoped_auth import scoped_login
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import bind_authenticated_session
from organizations.utils import update_organization_settings
from programs.models import Adult


class AccountOwnershipTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ownership-user")
        self.organization = Organization.objects.create(
            name="Ownership Organization", subdomain="ownership-org"
        )

    def test_account_can_have_one_organization_owner(self):
        ownership = AccountOwnership.objects.create(
            user=self.user, organization=self.organization
        )
        self.assertEqual(self.user.account_ownership, ownership)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AccountOwnership.objects.create(user=self.user, organization=None)

    def test_platform_ownership_is_explicit(self):
        ownership = AccountOwnership.objects.create(user=self.user, organization=None)
        self.assertIsNone(ownership.organization)
        self.assertTrue(
            AccountOwnership.objects.filter(
                user=self.user, organization__isnull=True
            ).exists()
        )

    def test_organization_cannot_be_deleted_while_accounts_are_owned(self):
        AccountOwnership.objects.create(user=self.user, organization=self.organization)
        with self.assertRaises(ProtectedError):
            self.organization.delete()

    def test_accounts_without_ownership_remain_unassigned(self):
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_separate_organizations_can_own_accounts_with_same_email(self):
        first = get_user_model().objects.create_user(
            username="tenant-one", email="shared@example.test"
        )
        second = get_user_model().objects.create_user(
            username="tenant-two", email="shared@example.test"
        )
        other_org = Organization.objects.create(
            name="Other Organization", subdomain="ownership-other"
        )
        AccountOwnership.objects.create(user=first, organization=self.organization)
        AccountOwnership.objects.create(user=second, organization=other_org)
        self.assertEqual(first.account_ownership.organization, self.organization)
        self.assertEqual(second.account_ownership.organization, other_org)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app", ALLOWED_HOSTS=[".momentumteam.app"]
)
class PlatformTenantTransitionTests(TestCase):
    def setUp(self):
        self.User = get_user_model()
        self.actor = self.User.objects.create_superuser(username="platform-operator")
        self.organization = Organization.objects.create(
            name="Transition Team", subdomain="transition-team"
        )
        self.client = Client()
        self.client.force_login(self.actor)
        self.request = RequestFactory().post("/", HTTP_HOST="momentumteam.app")
        self.request.user = self.actor
        self.request.organization = None
        self.request._is_platform_domain = True
        self.request.session = self.client.session

    def bind_actor(self):
        AccountOwnership.objects.create(
            user=self.actor,
            organization=None,
            login_email="operator@example.test",
            login_email_key="operator@example.test",
            login_email_verified_at=timezone.now(),
        )
        bind_authenticated_session(self.request)
        self.request.session.save()

    def make_combined_user(self):
        user = self.User.objects.create_superuser(username="combined-user")
        UserOrganizationMembership.objects.create(
            user=user, organization=self.organization, role="LeadMentor"
        )
        profile = Adult.objects.create(
            user=user,
            organization=self.organization,
            legal_first_name="Example",
            last_name="Mentor",
            is_mentor=True,
        )
        return user, profile

    def test_prepares_separate_platform_account_without_proving_email(self):
        from organizations.account_transition import prepare_platform_account

        self.bind_actor()
        user = prepare_platform_account(self.request, " New@Example.test ")
        owner = AccountOwnership.objects.get(user=user)
        self.assertNotEqual(user.pk, self.actor.pk)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.email, "")
        self.assertIsNone(owner.organization_id)
        self.assertEqual(owner.login_email, "New@Example.test")
        self.assertEqual(owner.login_email_key, "new@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.assertFalse(UserOrganizationMembership.objects.filter(user=user).exists())
        self.assertTrue(
            AuditLog.objects.filter(actor=self.actor, event=AuditEvent.ACCOUNT_CREATED)
            .filter(resource_id=str(user.pk))
            .exists()
        )

    def test_platform_preparation_rejects_non_superuser_and_tenant_host(self):
        from organizations.account_transition import prepare_platform_account

        self.request.organization = self.organization
        self.request._is_platform_domain = False
        with self.assertRaises(PermissionDenied):
            prepare_platform_account(self.request, "new@example.test")
        self.request.organization = None
        self.request._is_platform_domain = True
        self.request.user = self.User.objects.create_user(username="ordinary-user")
        with self.assertRaises(PermissionDenied):
            prepare_platform_account(self.request, "new@example.test")

    def test_platform_address_conflict_and_audit_failure_leave_no_new_user(self):
        from organizations.account_transition import prepare_platform_account

        self.bind_actor()
        other = self.User.objects.create_superuser(username="other-platform")
        AccountOwnership.objects.create(
            user=other,
            organization=None,
            login_email="taken@example.test",
            login_email_key="taken@example.test",
        )
        before = self.User.objects.count()
        with self.assertRaises(ValidationError):
            prepare_platform_account(self.request, "TAKEN@example.test")
        with patch("organizations.account_transition.log_event", return_value=None):
            with self.assertRaises(RuntimeError):
                prepare_platform_account(self.request, "new@example.test")
        self.assertEqual(self.User.objects.count(), before)

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_is_enabled_with_scoped_authentication(self):
        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, profile = self.make_combined_user()
        owner = convert_superuser_to_tenant(
            self.request,
            user.pk,
            self.organization.pk,
            "team@example.test",
            confirm_quiescent=True,
        )
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)
        self.assertEqual(profile.user_id, user.pk)
        self.assertEqual(owner.organization_id, self.organization.pk)
        self.assertIsNone(owner.login_email_verified_at)

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_initial_address_enforces_forced_organization_email_policy(self):
        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, _ = self.make_combined_user()
        update_organization_settings(
            self.organization,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )

        with self.assertRaises(ValidationError):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        self.assertTrue(get_user_model().objects.get(pk=user.pk).is_superuser)

        owner = convert_superuser_to_tenant(
            self.request,
            user.pk,
            self.organization.pk,
            "team@dept.school.example",
            confirm_quiescent=True,
        )
        self.assertEqual(owner.login_email, "team@dept.school.example")

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_initial_address_ignores_inactive_membership_roles(self):
        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, _ = self.make_combined_user()
        UserOrganizationMembership.objects.create(
            user=user, organization=self.organization, role="Parent", is_active=False
        )
        update_organization_settings(
            self.organization,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_parent_org_email": True,
            },
        )

        owner = convert_superuser_to_tenant(
            self.request,
            user.pk,
            self.organization.pk,
            "team@example.test",
            confirm_quiescent=True,
        )

        self.assertEqual(owner.login_email, "team@example.test")

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_preserves_team_user_and_requires_verified_separate_platform_session(
        self,
    ):
        from organizations.account_transition import convert_superuser_to_tenant

        user, profile = self.make_combined_user()
        with self.assertRaises(PermissionDenied):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        self.bind_actor()
        owner = convert_superuser_to_tenant(
            self.request,
            user.pk,
            self.organization.pk,
            "team@example.test",
            confirm_quiescent=True,
        )
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)
        self.assertTrue(user.is_active)
        self.assertEqual(profile.user_id, user.pk)
        self.assertEqual(owner.user_id, user.pk)
        self.assertEqual(owner.organization_id, self.organization.pk)
        self.assertEqual(owner.login_email_key, "team@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.actor.refresh_from_db()
        self.assertTrue(self.actor.is_superuser)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user,
                organization=self.organization,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )
        self.assertTrue(user.groups.filter(name="LeadMentor").exists())
        self.assertTrue(user.has_perm("programs.change_program"))
        audit = AuditLog.objects.get(
            actor=self.actor,
            event=AuditEvent.ROLE_CHANGED,
            resource_type="AccountOwnership",
            resource_id=str(owner.pk),
        )
        self.assertEqual(audit.after["user_id"], user.pk)
        self.assertTrue(audit.after["lead_mentor_group_added"])
        self.assertNotIn(user.username, audit.resource_repr)

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_rejects_self_foreign_membership_and_missing_confirmation(self):
        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, profile = self.make_combined_user()
        with self.assertRaises(PermissionDenied):
            convert_superuser_to_tenant(
                self.request,
                self.actor.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        with self.assertRaises(ValidationError):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=False,
            )
        other = Organization.objects.create(name="Other", subdomain="transition-other")
        UserOrganizationMembership.objects.create(
            user=user, organization=other, role="Mentor", is_active=False
        )
        with self.assertRaises(ValidationError):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertTrue(user.is_superuser)
        self.assertEqual(profile.user_id, user.pk)
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_rolls_back_if_audit_fails(self):
        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, profile = self.make_combined_user()
        with patch("organizations.account_transition.log_event", return_value=None):
            with self.assertRaises(RuntimeError):
                convert_superuser_to_tenant(
                    self.request,
                    user.pk,
                    self.organization.pk,
                    "team@example.test",
                    confirm_quiescent=True,
                )
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)
        self.assertEqual(profile.user_id, user.pk)
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())
        self.assertFalse(user.groups.filter(name="LeadMentor").exists())

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_rejects_direct_permissions_and_foreign_profiles(self):
        from django.contrib.auth.models import Permission

        from organizations.account_transition import convert_superuser_to_tenant

        self.bind_actor()
        user, profile = self.make_combined_user()
        permission = Permission.objects.first()
        user.user_permissions.add(permission)
        with self.assertRaises(ValidationError):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        user.user_permissions.remove(permission)
        foreign = Organization.objects.create(
            name="Foreign", subdomain="transition-foreign"
        )
        profile.organization = foreign
        profile.save(update_fields=["organization"])
        with self.assertRaises(ValidationError):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        user.refresh_from_db()
        self.assertTrue(user.is_superuser)
        self.assertFalse(AccountOwnership.objects.filter(user=user).exists())

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_split_rejects_a_session_bound_to_another_host(self):
        from organizations.account_transition import convert_superuser_to_tenant
        from organizations.scoped_auth_session import SESSION_BINDING_KEY

        self.bind_actor()
        user, _ = self.make_combined_user()
        self.request.session[SESSION_BINDING_KEY]["host"] = "elsewhere.example.test"
        with self.assertRaises(PermissionDenied):
            convert_superuser_to_tenant(
                self.request,
                user.pk,
                self.organization.pk,
                "team@example.test",
                confirm_quiescent=True,
            )
        user.refresh_from_db()
        self.assertTrue(user.is_superuser)

    def test_platform_preparation_view_requires_confirmation_and_csrf(self):
        self.bind_actor()
        url = reverse("platform_admin:prepare_platform_account")
        response = self.client.get(url, HTTP_HOST="momentumteam.app")
        self.assertContains(response, "Prepare a separate platform account")
        self.assertIn("no-store", response["Cache-Control"])
        before = self.User.objects.count()
        response = self.client.post(
            url, {"login_email": "new@example.test"}, HTTP_HOST="momentumteam.app"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.User.objects.count(), before)
        csrf_client = Client(enforce_csrf_checks=True)
        scoped_login(csrf_client, self.actor, platform=True)
        response = csrf_client.post(
            url,
            {"login_email": "new@example.test", "confirmed_identity": "on"},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            url,
            {"login_email": "new@example.test", "confirmed_identity": "on"},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AccountOwnership.objects.filter(
                organization__isnull=True, login_email_key="new@example.test"
            ).exists()
        )

    def test_transition_views_deny_ordinary_users_and_tenant_hosts(self):
        url = reverse("platform_admin:prepare_platform_account")
        self.client.post(
            url,
            {"login_email": "new@example.test", "confirmed_identity": "on"},
            HTTP_HOST="transition-team.momentumteam.app",
        )
        self.assertFalse(AccountOwnership.objects.exists())
        self.client.force_login(self.User.objects.create_user(username="ordinary"))
        response = self.client.post(
            url,
            {"login_email": "new@example.test", "confirmed_identity": "on"},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(AccountOwnership.objects.exists())

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_conversion_view_is_available_after_cutover_and_requires_confirmation(self):
        user, _ = self.make_combined_user()
        self.bind_actor()
        url = reverse("platform_admin:convert_tenant_account", args=[user.pk])
        response = self.client.get(url, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["scoped_auth_enabled"])
        self.assertContains(response, "Convert account")
        response = self.client.post(
            url,
            {
                "organization": self.organization.pk,
                "login_email": "team@example.test",
                "confirmed_identity": "on",
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.is_superuser)

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_bound_platform_account_can_convert_reviewed_tenant_account(self):
        user, profile = self.make_combined_user()
        self.bind_actor()
        response = self.client.post(
            reverse("platform_admin:convert_tenant_account", args=[user.pk]),
            {
                "organization": self.organization.pk,
                "login_email": "team@example.test",
                "confirmed_identity": "on",
                "confirmed_quiescent": "on",
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)
        self.assertEqual(profile.user_id, user.pk)
        self.assertEqual(user.account_ownership.organization, self.organization)
