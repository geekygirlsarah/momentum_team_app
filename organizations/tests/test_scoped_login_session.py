from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, TransactionTestCase, override_settings

from audit.events import AuditEvent
from audit.models import AuditLog, LoginAddressAuditDetail
from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.login_address_reservation import reserve_login_address
from organizations.login_challenge import issue_challenge
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.scoped_auth_session import ScopedSessionGuardMiddleware
from organizations.scoped_login_session import complete_scoped_login
from organizations.tests.identity_migration_helpers import legacy_identity_collisions


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
    SCOPED_AUTH_ROUTES_ENABLED=True,
)
class ScopedLoginSessionTests(TransactionTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", slug="login-session-alpha", subdomain="login-session-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="login-session-beta", subdomain="login-session-beta"
        )
        self.user = get_user_model().objects.create_user(username="login-session-user")
        self.owner = AccountOwnership.objects.create(
            user=self.user,
            organization=self.alpha,
            login_email="user@example.test",
            login_email_key="user@example.test",
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.alpha, role="Mentor"
        )
        self.session = SessionStore()
        self.session.create()

    def request(self, host="login-session-alpha.momentumteam.app"):
        request = self.factory.post("/login/confirm/", HTTP_HOST=host)
        request.session = self.session
        request.user = AnonymousUser()
        OrganizationMiddleware(lambda req: None)(request)
        return request

    def issue(self, request):
        return issue_challenge(request, "user@example.test", client_ip="192.0.2.1")

    def test_correct_code_creates_bound_django_session_and_prevents_replay(self):
        request = self.request()
        original_session_key = self.session.session_key
        issued = self.issue(request)
        self.assertTrue(
            complete_scoped_login(request, issued.challenge_id, issued.code)
        )
        self.owner.refresh_from_db()
        self.assertIsNotNone(self.owner.login_email_verified_at)
        audit = AuditLog.objects.get(event=AuditEvent.LOGIN_ADDRESS_VERIFIED)
        detail = LoginAddressAuditDetail.objects.get(audit_log=audit)
        self.assertIsNone(detail.old_address)
        self.assertEqual(detail.new_address, "user@example.test")
        self.assertNotIn("user@example.test", audit.after)
        self.assertNotEqual(original_session_key, self.session.session_key)
        self.session.save()
        resumed = self.request()
        resumed.session = SessionStore(session_key=self.session.session_key)
        AuthenticationMiddleware(lambda req: None).process_request(resumed)
        self.assertEqual(resumed.user.pk, self.user.pk)
        guard = ScopedSessionGuardMiddleware(lambda req: HttpResponse("ok"))
        self.assertEqual(guard(resumed).status_code, 200)
        foreign = self.request("login-session-beta.momentumteam.app")
        foreign.session = resumed.session
        foreign.user = resumed.user
        self.assertEqual(guard(foreign).status_code, 403)
        replay = self.request()
        replay.session = SessionStore()
        replay.session.create()
        self.assertFalse(
            complete_scoped_login(replay, issued.challenge_id, issued.code)
        )

    def test_invalid_or_wrong_host_code_does_not_create_session(self):
        request = self.request()
        issued = self.issue(request)
        wrong = "000000" if issued.code != "000000" else "111111"
        self.assertFalse(complete_scoped_login(request, issued.challenge_id, wrong))
        self.assertFalse(
            complete_scoped_login(
                self.request("login-session-beta.momentumteam.app"),
                issued.challenge_id,
                issued.code,
            )
        )
        self.assertNotIn("_auth_user_id", self.session)
        self.owner.refresh_from_db()
        self.assertIsNone(self.owner.login_email_verified_at)

    def test_first_login_audit_failure_does_not_verify_identity_or_login(self):
        request = self.request()
        issued = self.issue(request)
        with patch("organizations.scoped_login_session.log_event", return_value=None):
            with self.assertRaisesMessage(RuntimeError, "audit"):
                complete_scoped_login(request, issued.challenge_id, issued.code)

        self.owner.refresh_from_db()
        self.assertIsNone(self.owner.login_email_verified_at)
        self.assertNotIn("_auth_user_id", request.session)
        self.assertFalse(AuditLog.objects.filter().exists())

    def test_existing_authenticated_session_is_not_replaced_or_consumed(self):
        request = self.request()
        issued = self.issue(request)
        request.user = self.user
        with self.assertRaises(PermissionDenied):
            complete_scoped_login(request, issued.challenge_id, issued.code)
        self.assertTrue(
            complete_scoped_login(self.request(), issued.challenge_id, issued.code)
        )

    def test_revoked_membership_prevents_login(self):
        request = self.request()
        issued = self.issue(request)
        self.membership.is_active = False
        self.membership.save(update_fields=["is_active"])
        self.assertFalse(
            complete_scoped_login(request, issued.challenge_id, issued.code)
        )
        self.assertNotIn("_auth_user_id", self.session)

    def test_platform_account_can_only_create_platform_session(self):
        admin = get_user_model().objects.create_superuser(
            username="login-session-admin"
        )
        AccountOwnership.objects.create(
            user=admin,
            organization=None,
            login_email="user@example.test",
            login_email_key="user@example.test",
        )
        platform = self.request("momentumteam.app")
        issued = self.issue(platform)
        self.assertFalse(
            complete_scoped_login(self.request(), issued.challenge_id, issued.code)
        )
        self.assertTrue(
            complete_scoped_login(platform, issued.challenge_id, issued.code)
        )
        self.session.save()
        guard = ScopedSessionGuardMiddleware(lambda req: HttpResponse("ok"))
        self.assertEqual(guard(platform).status_code, 200)
        tenant = self.request()
        tenant.user = platform.user
        self.assertEqual(guard(tenant).status_code, 403)

    def test_unknown_account_cannot_create_a_session(self):
        request = self.request()
        issued = issue_challenge(request, "missing@example.test", client_ip="192.0.2.1")
        self.assertFalse(
            complete_scoped_login(request, issued.challenge_id, issued.code)
        )
        self.assertNotIn("_auth_user_id", self.session)

    def test_identity_change_between_verification_and_binding_denies_login(self):
        request = self.request()
        issued = self.issue(request)
        from organizations.scoped_auth_session import bind_authenticated_session

        def change_identity_then_bind(request, **kwargs):
            self.owner.login_email = "changed@example.test"
            self.owner.login_email_key = "changed@example.test"
            self.owner.save(update_fields=["login_email", "login_email_key"])
            return bind_authenticated_session(request, **kwargs)

        with patch(
            "organizations.scoped_login_session.bind_authenticated_session",
            side_effect=change_identity_then_bind,
        ):
            with self.assertRaises(PermissionDenied):
                complete_scoped_login(request, issued.challenge_id, issued.code)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)

    @legacy_identity_collisions
    def test_collision_between_verification_and_binding_denies_login(self):
        request = self.request()
        issued = self.issue(request)
        from organizations.scoped_auth_session import bind_authenticated_session

        def reserve_then_bind(request, **kwargs):
            reserve_login_address(
                self.owner, kind="personal", email="user@example.test"
            )
            return bind_authenticated_session(request, **kwargs)

        with patch(
            "organizations.scoped_login_session.bind_authenticated_session",
            side_effect=reserve_then_bind,
        ):
            with self.assertRaises(PermissionDenied):
                complete_scoped_login(request, issued.challenge_id, issued.code)
        self.assertFalse(request.user.is_authenticated)
        self.assertNotIn("_auth_user_id", request.session)
