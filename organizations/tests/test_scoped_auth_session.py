from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.http import HttpResponse
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.middleware import LoginRequiredMiddleware, OrganizationMiddleware
from organizations.login_address_reservation import reserve_login_address
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationDomain,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import (
    ScopedSessionGuardMiddleware,
    bind_authenticated_session,
)
from organizations.tests.identity_migration_helpers import legacy_identity_collisions


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "custom.example.test", "unknown.example.test"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
)
class ScopedAuthSessionTests(TransactionTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", slug="session-alpha", subdomain="session-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="session-beta", subdomain="session-beta"
        )
        User = get_user_model()
        self.user = User.objects.create_user(username="session-alpha-user")
        self.owner = AccountOwnership.objects.create(
            user=self.user,
            organization=self.alpha,
            login_email="alpha@example.test",
            login_email_key="alpha@example.test",
            login_email_verified_at=timezone.now(),
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.alpha, role="Mentor"
        )
        self.admin = User.objects.create_superuser(username="session-platform-admin")
        AccountOwnership.objects.create(
            user=self.admin,
            organization=None,
            login_email="platform@example.test",
            login_email_key="platform@example.test",
            login_email_verified_at=timezone.now(),
        )
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.alpha,
            hostname="custom.example.test",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.admin,
        )
        self.session = SessionStore()
        self.session.create()
        self.session["_auth_user_id"] = str(self.user.pk)

    def request(self, host="session-alpha.momentumteam.app", user=None, path="/"):
        request = self.factory.get(path, HTTP_HOST=host)
        request.session = self.session
        request.user = user if user is not None else self.user
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def response(self, request):
        return ScopedSessionGuardMiddleware(lambda req: HttpResponse("ok"))(request)

    def test_scoped_guard_follows_authentication_organization_and_host_resolution(self):
        middleware = settings.MIDDLEWARE
        guard = middleware.index(
            "organizations.scoped_auth_session.ScopedSessionGuardMiddleware"
        )
        self.assertGreater(
            guard,
            middleware.index("django.contrib.auth.middleware.AuthenticationMiddleware"),
        )
        self.assertGreater(
            guard, middleware.index("GoSAdminPortal.middleware.OrganizationMiddleware")
        )
        self.assertGreater(
            guard,
            middleware.index("GoSAdminPortal.middleware.RootDomainGuardMiddleware"),
        )

    def test_bound_session_is_valid_only_for_its_exact_host(self):
        bind_authenticated_session(self.request())
        self.assertEqual(self.response(self.request()).status_code, 200)
        for host in (
            "session-beta.momentumteam.app",
            "custom.example.test",
            "momentumteam.app",
            "unknown.example.test",
        ):
            with self.subTest(host=host):
                self.assertEqual(self.response(self.request(host)).status_code, 403)
        self.assertEqual(self.response(self.request()).status_code, 200)

    def test_unresolved_authenticated_host_is_rejected_before_view(self):
        bind_authenticated_session(self.request())
        called = []
        request = self.request("unknown.example.test")
        response = ScopedSessionGuardMiddleware(
            lambda req: called.append(req) or HttpResponse("view ran")
        )(request)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(called, [])

    def test_custom_domain_session_is_distinct_from_subdomain(self):
        request = self.request("custom.example.test")
        bind_authenticated_session(request)
        self.assertEqual(self.response(request).status_code, 200)
        self.assertEqual(self.response(self.request()).status_code, 403)

    def test_platform_and_tenant_users_cannot_cross_hosts(self):
        self.session["_auth_user_id"] = str(self.admin.pk)
        platform = self.request("momentumteam.app", user=self.admin)
        bind_authenticated_session(platform)
        self.assertEqual(self.response(platform).status_code, 200)
        self.assertEqual(self.response(self.request(user=self.admin)).status_code, 403)
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request(user=self.admin))

    def test_missing_or_different_session_user_is_denied(self):
        self.assertEqual(self.response(self.request()).status_code, 403)
        bind_authenticated_session(self.request())
        self.session["_auth_user_id"] = str(self.admin.pk)
        self.assertEqual(self.response(self.request()).status_code, 403)
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request())

    def test_session_binding_rechecks_forced_organization_email_policy(self):
        self.alpha.settings = {
            "org_account_enabled": True,
            "org_email_domain": "school.example",
            "force_mentor_org_email": True,
        }
        self.alpha.save(update_fields=["settings"])

        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request())

    def test_revoked_membership_user_or_organization_is_denied(self):
        for target in (self.membership, self.user, self.alpha):
            with self.subTest(target=target):
                bind_authenticated_session(self.request())
                target.is_active = False
                target.save(update_fields=["is_active"])
                self.assertEqual(self.response(self.request()).status_code, 403)
                target.is_active = True
                target.save(update_fields=["is_active"])

    def test_owner_change_denies_existing_session(self):
        bind_authenticated_session(self.request())
        self.owner.organization = self.beta
        self.owner.save(update_fields=["organization"])
        self.assertEqual(self.response(self.request()).status_code, 403)
        self.assertEqual(
            self.response(self.request("session-beta.momentumteam.app")).status_code,
            403,
        )

    def test_login_identity_change_invalidates_binding_without_storing_email(self):
        self.owner.login_email = "first@example.test"
        self.owner.login_email_key = "first@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        bind_authenticated_session(self.request())
        self.assertNotIn("first@example.test", repr(dict(self.session.items())))
        self.owner.login_email = "second@example.test"
        self.owner.login_email_key = "second@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        self.assertEqual(self.response(self.request()).status_code, 403)

    @legacy_identity_collisions
    def test_reserved_identity_collision_denies_binding_and_existing_session(self):
        self.owner.login_email = "first@example.test"
        self.owner.login_email_key = "first@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        bind_authenticated_session(self.request())
        reserve_login_address(self.owner, kind="personal", email="first@example.test")
        self.assertEqual(self.response(self.request()).status_code, 403)
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request())

    def test_real_django_login_and_reloaded_session_can_be_bound(self):
        request = self.request(user=AnonymousUser())
        auth_login(
            request, self.user, backend="django.contrib.auth.backends.ModelBackend"
        )
        bind_authenticated_session(request)
        request.session.save()
        resumed = self.factory.get("/", HTTP_HOST="session-alpha.momentumteam.app")
        resumed.session = SessionStore(session_key=request.session.session_key)
        AuthenticationMiddleware(lambda req: None).process_request(resumed)
        OrganizationMiddleware(lambda req: None)(resumed)
        self.assertEqual(self.response(resumed).status_code, 200)
        self.assertEqual(resumed.user.pk, self.user.pk)

    def test_expired_django_session_is_anonymous_and_cannot_reach_tenant_view(self):
        request = self.request(user=AnonymousUser())
        auth_login(
            request, self.user, backend="django.contrib.auth.backends.ModelBackend"
        )
        bind_authenticated_session(request)
        request.session.set_expiry(-1)
        request.session.save()

        expired_request = self.factory.get(
            "/programs/", HTTP_HOST="session-alpha.momentumteam.app"
        )
        expired_request.session = SessionStore(session_key=request.session.session_key)
        AuthenticationMiddleware(lambda req: None).process_request(expired_request)
        OrganizationMiddleware(lambda req: None)(expired_request)

        self.assertFalse(expired_request.user.is_authenticated)
        response = LoginRequiredMiddleware(
            ScopedSessionGuardMiddleware(lambda req: HttpResponse("view ran"))
        )(expired_request)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/"))

    def test_account_replacement_requires_a_new_binding(self):
        request = self.request()
        auth_login(
            request, self.user, backend="django.contrib.auth.backends.ModelBackend"
        )
        bind_authenticated_session(request)
        other = get_user_model().objects.create_user(username="session-other-user")
        AccountOwnership.objects.create(
            user=other,
            organization=self.alpha,
            login_email="other@example.test",
            login_email_key="other@example.test",
            login_email_verified_at=timezone.now(),
        )
        UserOrganizationMembership.objects.create(
            user=other, organization=self.alpha, role="Mentor"
        )
        auth_login(request, other, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.response(request).status_code, 403)
        bind_authenticated_session(request)
        request.session.save()
        self.assertEqual(self.response(request).status_code, 200)

    def test_anonymous_requests_pass_and_cannot_bind(self):
        request = self.request(user=AnonymousUser())
        self.assertEqual(self.response(request).status_code, 200)
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(request)

    def test_unbound_sessions_can_only_use_safe_auth_and_handoff_routes(self):
        for path in (
            "/login/",
            "/tenant-login/",
            "/tenant-logout/",
            "/platform-admin/login/",
            "/platform-admin/logout/",
            "/organizations/support-impersonation/handoff/",
            "/organizations/support-impersonation/redeem/",
            "/organizations/support-impersonation/resume/",
            "/organizations/support-impersonation/confirm/",
            "/platform-admin/impersonate/stop/",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    self.response(self.request(path=path)).status_code, 200
                )
        self.assertEqual(
            self.response(self.request(path="/accounts/login/")).status_code, 403
        )

    def test_guard_does_not_enforce_before_scoped_cutover_flag(self):
        request = self.request()
        with override_settings(SCOPED_AUTH_ROUTES_ENABLED=False):
            response = self.response(request)
        self.assertEqual(response.status_code, 200)

    def test_lightweight_routes_do_not_access_user_session_or_database(self):
        for path in ("/health", "/health/", "/static/example.css", "/media/file"):
            with self.subTest(path=path):
                request = self.factory.get(path)
                with self.assertNumQueries(0):
                    self.assertEqual(self.response(request).status_code, 200)

    def test_binding_requires_an_authenticated_session_user(self):
        self.session.pop("_auth_user_id")
        self.session._session_key = None
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request())

    def test_unverified_login_identity_cannot_bind_a_session(self):
        self.owner.login_email_verified_at = None
        self.owner.save(update_fields=["login_email_verified_at"])
        with self.assertRaises(PermissionDenied):
            bind_authenticated_session(self.request())

    def test_unverified_identity_revokes_an_existing_session(self):
        bind_authenticated_session(self.request())
        self.owner.login_email_verified_at = None
        self.owner.save(update_fields=["login_email_verified_at"])

        self.assertEqual(self.response(self.request()).status_code, 403)

    def test_database_rejects_verified_identity_without_login_address(self):
        with self.assertRaises(IntegrityError):
            AccountOwnership.objects.create(
                user=get_user_model().objects.create_user(
                    username="session-missing-verified-address"
                ),
                organization=self.alpha,
                login_email_verified_at=timezone.now(),
            )
