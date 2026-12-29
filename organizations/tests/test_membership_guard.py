from unittest.mock import patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from audit.events import AuditEvent
from audit.models import AuditLog
from GoSAdminPortal.middleware import TenantMembershipGuardMiddleware
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationInvitation,
    UserOrganizationMembership,
)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=["*"],
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class TenantMembershipGuardTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Guard Team", slug="guard-team", subdomain="guard-team"
        )
        self.other = Organization.objects.create(
            name="Other Team", slug="other-team", subdomain="other-team"
        )
        self.user = get_user_model().objects.create_user(
            username="guard-user", email="guard@example.com"
        )
        self.host = "guard-team.momentumteam.app"

    def membership(self, user=None, organization=None, role="Student", is_active=True):
        return UserOrganizationMembership.objects.create(
            user=user or self.user,
            organization=organization or self.organization,
            role=role,
            is_active=is_active,
        )

    def test_membership_scope_and_uniqueness_are_organization_local(self):
        first = self.membership(role="Mentor")
        other_org = self.membership(organization=self.other, role="Mentor")

        self.assertEqual(
            set(UserOrganizationMembership.objects.for_organization(None)),
            {first, other_org},
        )
        self.assertEqual(
            list(
                UserOrganizationMembership.objects.for_organization(self.organization)
            ),
            [first],
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.membership(role="Mentor")

    def tenant_get(self, path="/"):
        return self.client.get(path, HTTP_HOST=self.host)

    def membership_guard_get(self, user=None, organization=None):
        request = RequestFactory().get("/", HTTP_HOST=self.host)
        user = self.user if user is None else user
        request.user = get_user_model().objects.get(pk=user.pk)
        request.organization = (
            self.organization if organization is None else organization
        )
        return TenantMembershipGuardMiddleware(
            lambda current_request: HttpResponse("ok")
        )(request)

    def test_active_membership_allows_each_role(self):
        for role, _ in UserOrganizationMembership.ROLE_CHOICES:
            with self.subTest(role=role):
                membership = self.membership(role=role)
                scoped_login(
                    self.client,
                    self.user,
                    organization=self.organization,
                    host=self.host,
                    login_email=self.user.email,
                )
                self.assertRedirects(
                    self.tenant_get(),
                    reverse("profile_dashboard"),
                    fetch_redirect_response=False,
                )
                membership.delete()

    def test_missing_inactive_and_cross_organization_memberships_denied(self):
        self.client.force_login(self.user)
        self.assertEqual(self.tenant_get().status_code, 403)
        self.membership(is_active=False)
        self.assertEqual(self.tenant_get().status_code, 403)
        self.membership(organization=self.other)
        self.assertEqual(self.tenant_get().status_code, 403)
        scoped_login(
            self.client,
            self.user,
            organization=self.other,
            host="other-team.momentumteam.app",
            login_email=self.user.email,
        )
        self.assertEqual(
            self.client.get("/", HTTP_HOST="other-team.momentumteam.app").status_code,
            302,
        )

    def test_membership_guard_itself_denies_missing_inactive_and_foreign_memberships(
        self,
    ):
        self.assertEqual(self.membership_guard_get().status_code, 403)
        self.membership(is_active=False)
        self.assertEqual(self.membership_guard_get().status_code, 403)
        self.membership(organization=self.other)
        self.assertEqual(self.membership_guard_get().status_code, 403)
        active = self.membership(role="Mentor")
        self.assertEqual(self.membership_guard_get().status_code, 200)
        active.is_active = False
        active.save(update_fields=["is_active"])
        self.assertEqual(self.membership_guard_get().status_code, 403)

    def test_group_only_lead_mentor_cannot_enter_tenant(self):
        self.user.groups.add(Group.objects.get_or_create(name="LeadMentor")[0])
        self.client.force_login(self.user)
        self.assertEqual(self.tenant_get().status_code, 403)

    def test_any_active_role_allows_access_and_revocation_takes_effect(self):
        self.membership(role="Mentor", is_active=False)
        active = self.membership(role="Parent")
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            host=self.host,
            login_email=self.user.email,
        )
        self.assertEqual(self.tenant_get().status_code, 302)
        active.is_active = False
        active.save(update_fields=["is_active"])
        self.assertEqual(self.tenant_get().status_code, 403)

    def test_platform_superuser_session_cannot_enter_tenant_host(self):
        admin = get_user_model().objects.create_superuser(username="guard-admin")
        scoped_login(self.client, admin, platform=True)
        self.assertEqual(self.client.get("/", HTTP_HOST=self.host).status_code, 403)

    def test_nonmember_can_end_an_audited_impersonation_session(self):
        admin = get_user_model().objects.create_superuser(username="guard-admin")
        self.client.force_login(self.user)
        session = self.client.session
        session["impersonator_id"] = admin.pk
        session.save()
        self.assertEqual(self.tenant_get().status_code, 403)
        response = self.client.post(
            reverse("platform_admin:impersonate_stop"), HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.IMPERSONATION_ENDED, actor=admin
            ).exists()
        )

    def test_mixed_public_private_prefixes_and_unrelated_account_paths_denied(self):
        self.client.force_login(self.user)
        for path in (
            "/apply/",
            "/apply/review/",
            "/calendar/feeds/",
            "/calendar/api/events/",
            "/guest/review/",
            "/accounts/email/",
            "/organizations/invitations/extra/path/",
            "/platform-admin/",
            "/mentor-agreement/",
        ):
            with self.subTest(path=path):
                expected_status = 404 if path.startswith("/accounts/") else 403
                self.assertEqual(self.tenant_get(path).status_code, expected_status)

    def test_anonymous_login_signup_and_public_application_remain_reachable(self):
        for path in ("/accounts/login/", "/accounts/signup/", "/apply/"):
            with self.subTest(path=path):
                self.assertNotEqual(self.tenant_get(path).status_code, 403)
        response = self.tenant_get("/programs/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/tenant-login/", response["Location"])

    def test_policy_pages_are_public_and_cross_host_tenant_data_is_denied(self):
        self.membership(organization=self.other)
        self.client.logout()
        for path in ("/privacy/", "/terms/"):
            with self.subTest(path=path):
                response = self.tenant_get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.wsgi_request.organization, self.organization)
                self.assertNotContains(response, self.other.name)

        scoped_login(
            self.client,
            self.user,
            organization=self.other,
            host="other-team.momentumteam.app",
            login_email=self.user.email,
        )
        self.assertEqual(self.tenant_get().status_code, 403)

    def test_nonmember_accepts_lead_mentor_invitation_with_verified_code(self):
        inviter = get_user_model().objects.create_user(username="guard-inviter")
        self.membership(user=inviter, role="LeadMentor")
        invitation = OrganizationInvitation.objects.create(
            organization=self.organization,
            email=self.user.email,
            role="LeadMentor",
            invited_by=inviter,
        )
        path = reverse("organizations:accept_invitation", args=[invitation.token])
        response = self.tenant_get(path)
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "A verification code will be sent to the invitation address."
        )
        self.assertNotContains(response, self.user.email)

        with patch(
            "organizations.invitation_bootstrap.send_otp_email", return_value=1
        ) as send_code:
            response = self.client.post(
                path,
                {"action": "request_code"},
                HTTP_HOST=self.host,
                HTTP_CF_CONNECTING_IP="203.0.113.7",
            )
        self.assertEqual(response.status_code, 302)
        code = send_code.call_args.args[1]

        response = self.client.post(
            path,
            {"action": "verify_code", "code": code},
            HTTP_HOST=self.host,
            HTTP_CF_CONNECTING_IP="203.0.113.7",
        )
        self.assertEqual(response.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, OrganizationInvitation.STATUS_ACCEPTED)
        created_user = get_user_model().objects.get(
            account_ownership__login_email_key="guard@example.com"
        )
        membership = UserOrganizationMembership.objects.get(
            user=created_user, organization=self.organization
        )
        self.assertEqual(membership.role, "LeadMentor")
        self.assertTrue(membership.is_active)
        self.assertIsNotNone(created_user.account_ownership.login_email_verified_at)

    @override_settings(
        DEBUG=False, TESTING=False, TOSEND_WEBHOOK_SECRET=""
    )  # nosec B106
    def test_api_sessions_are_guarded_but_anonymous_api_and_webhook_reach_views(self):
        api_path = "/api/v1/kiosk/999999/ping/"
        self.assertNotEqual(self.tenant_get(api_path).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.tenant_get(api_path).status_code, 403)
        self.client.logout()
        for path in ("/api/webhooks/tosend/", "/programs/webhooks/tosend/"):
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    data="{}",
                    content_type="application/json",
                    HTTP_HOST=self.host,
                )
                self.assertEqual(response.status_code, 401)

    def test_root_and_unknown_hosts_keep_existing_routing(self):
        self.client.logout()
        self.assertEqual(
            self.client.get("/", HTTP_HOST="momentumteam.app").status_code, 200
        )
        self.assertEqual(
            self.client.get("/", HTTP_HOST="unknown.momentumteam.app").status_code,
            404,
        )

    def test_root_notification_alias_redirects_safe_superuser_requests(self):
        admin = get_user_model().objects.create_superuser(username="guard-admin")
        scoped_login(self.client, admin, platform=True)

        for path in ("/programs/announcements/", "/programs/notifications/"):
            for request_method in (self.client.get, self.client.head):
                with self.subTest(path=path, method=request_method.__name__):
                    response = request_method(path, HTTP_HOST="momentumteam.app")
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(
                        response["Location"], "/platform-admin/announcements/"
                    )

            response = self.client.post(path, HTTP_HOST="momentumteam.app")
            with self.subTest(path=path, method="post"):
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], "/")

    def test_middleware_order(self):
        login = settings.MIDDLEWARE.index(
            "GoSAdminPortal.middleware.LoginRequiredMiddleware"
        )
        self.assertEqual(
            settings.MIDDLEWARE[login + 1 : login + 3],
            [
                "GoSAdminPortal.middleware.TenantMembershipGuardMiddleware",
                "GoSAdminPortal.middleware.MentorAgreementMiddleware",
            ],
        )

    def test_lightweight_paths_do_not_resolve_user_or_query_membership(self):
        from GoSAdminPortal.middleware import TenantMembershipGuardMiddleware

        def unexpected_user_access():
            raise AssertionError("lightweight request resolved the session user")

        middleware = TenantMembershipGuardMiddleware(lambda request: HttpResponse("ok"))
        for path in (
            settings.STATIC_URL + "asset.css",
            settings.MEDIA_URL + "file",
            "/health",
            "/health/",
        ):
            with self.subTest(path=path):
                request = RequestFactory().get(path)
                request.organization = self.organization
                request.user = SimpleLazyObject(unexpected_user_access)
                with self.assertNumQueries(0):
                    self.assertEqual(middleware(request).status_code, 200)
