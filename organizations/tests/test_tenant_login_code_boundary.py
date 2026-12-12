from unittest.mock import patch

from allauth.account.internal.stagekit import stash_login, unstash_login
from allauth.account.views import confirm_login_code
from allauth.core import context as allauth_context
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationDomain,
    UserOrganizationMembership,
)
from organizations.tenant_login_code import (
    TenantRequestLoginCodeView,
    tenant_login_code_confirmation,
)
from organizations.tenant_login_forms import TenantLoginForm


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "unknown.example.test", "custom.example.test"],
    ACCOUNT_LOGIN_METHODS={"email"},
    ACCOUNT_LOGIN_BY_CODE_ENABLED=True,
    ACCOUNT_SIGNUP_FIELDS=["email*"],
    ACCOUNT_PREVENT_ENUMERATION=True,
)
class TenantLoginCodeBoundaryTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.alpha = Organization.objects.create(
            name="Alpha", slug="code-alpha", subdomain="code-alpha"
        )
        self.beta = Organization.objects.create(
            name="Beta", slug="code-beta", subdomain="code-beta"
        )
        self.user = User.objects.create_user(
            username="code-user", email="a@example.test"
        )
        self.owner = AccountOwnership.objects.create(
            user=self.user,
            organization=self.alpha,
            login_email="a@example.test",
            login_email_key="a@example.test",
        )
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.alpha, role="Mentor"
        )
        self.session = {}

    def request(self, host, path="/accounts/login/", data=None):
        request = self.factory.post(path, data or {}, HTTP_HOST=host)
        request.session = self.session
        request.user = AnonymousUser()
        OrganizationMiddleware(lambda req: None)(request)
        return request

    @patch(
        "allauth.account.internal.flows.login_by_code.LoginCodeVerificationProcess.send"
    )
    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def initiate(
        self,
        source,
        _rate,
        _send,
        email="a@example.test",
        host="code-alpha.momentumteam.app",
    ):
        request = self.request(host, data={"email": email})
        with allauth_context.request_context(request):
            if source == "main":
                form = TenantLoginForm(request=request, data={"login": email})
                self.assertTrue(form.is_valid(), form.errors)
                response = form.login(request)
            else:
                response = TenantRequestLoginCodeView.as_view()(request)
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(unstash_login(request, peek=True))

    def confirm(self, host, data=None):
        request = self.request(host, "/accounts/login/code/confirm/", data)
        callback = tenant_login_code_confirmation(lambda req: HttpResponse("passed"))
        with allauth_context.request_context(request):
            return callback(request)

    def test_both_initiation_paths_bind_confirmation_and_resend(self):
        for source in ("main", "request"):
            for data in ({"code": "123456"}, {"action": "resend"}):
                with self.subTest(source=source, data=data):
                    self.session.clear()
                    self.initiate(source)
                    self.assertEqual(
                        self.confirm("code-alpha.momentumteam.app", data).status_code,
                        200,
                    )
                    self.assertEqual(
                        self.confirm("code-beta.momentumteam.app", data).status_code,
                        302,
                    )
                    self.assertNotIn("account_login", self.session)

    def test_root_unknown_host_and_missing_binding_are_denied(self):
        for host in ("momentumteam.app", "unknown.example.test"):
            with self.subTest(host=host):
                self.initiate("main")
                self.assertEqual(self.confirm(host).status_code, 302)
        self.initiate("main")
        request = self.request("code-alpha.momentumteam.app")
        login = unstash_login(request, peek=True)
        login.state.pop("tenant_login_scope")
        stash_login(request, login)
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 302)

    def test_membership_revocation_and_account_deactivation_abort_pending_code(self):
        for revoke in ("membership", "user", "organization"):
            with self.subTest(revoke=revoke):
                self.initiate("main")
                target = {
                    "membership": self.membership,
                    "user": self.user,
                    "organization": self.alpha,
                }[revoke]
                target.is_active = False
                target.save(update_fields=["is_active"])
                self.assertEqual(
                    self.confirm("code-alpha.momentumteam.app").status_code, 302
                )
                self.assertNotIn("account_login", self.session)
                target.is_active = True
                target.save(update_fields=["is_active"])

    def test_unknown_account_cannot_gain_access_if_created_after_request(self):
        self.initiate("main", email="new@example.test")
        user = User.objects.create_user(
            username="new-code-user", email="new@example.test"
        )
        AccountOwnership.objects.create(
            user=user,
            organization=self.alpha,
            login_email="new@example.test",
            login_email_key="new@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.alpha, role="Mentor"
        )
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 302)

    def test_pending_code_tracks_scoped_identity_not_user_email(self):
        self.initiate("main")
        self.user.email = "changed-profile@example.test"
        self.user.save(update_fields=["email"])
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 200)
        self.owner.login_email = "changed@example.test"
        self.owner.login_email_key = "changed@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 302)
        self.owner.login_email = "a@example.test"
        self.owner.login_email_key = "a@example.test"
        self.owner.save(update_fields=["login_email", "login_email_key"])
        self.initiate("main")
        duplicate = User.objects.create_user(
            username="duplicate", email="a@example.test"
        )
        AccountOwnership.objects.create(
            user=duplicate,
            organization=self.alpha,
            login_email="other@example.test",
            login_email_key="other@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=duplicate, organization=self.alpha, role="Mentor"
        )
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 200)

    def test_mismatched_pending_user_is_denied(self):
        self.initiate("main")
        request = self.request("code-alpha.momentumteam.app")
        login = unstash_login(request, peek=True)
        login.state["stages"]["login_by_code"]["data"]["user_id"] = "999999"
        stash_login(request, login)
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 302)

    @patch(
        "allauth.account.internal.flows.login_by_code.LoginCodeVerificationProcess.send"
    )
    @patch("organizations.tenant_login_forms.ratelimit.consume", return_value=True)
    def test_unknown_host_cannot_initiate_or_send_code(self, _rate, send):
        request = self.request("unknown.example.test")
        with allauth_context.request_context(request):
            form = TenantLoginForm(request=request, data={"login": "a@example.test"})
            self.assertTrue(form.is_valid(), form.errors)
            with self.assertRaises(PermissionDenied):
                form.login(request)
        send.assert_not_called()

    def test_same_organization_custom_domain_is_a_distinct_host(self):
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.alpha,
            hostname="custom.example.test",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.user,
        )
        self.initiate("main")
        self.assertEqual(self.confirm("custom.example.test").status_code, 302)
        self.assertNotIn("account_login", self.session)
        self.initiate("request", host="custom.example.test")
        self.assertEqual(self.confirm("custom.example.test").status_code, 200)

    def test_platform_code_is_not_valid_on_an_organization_host(self):
        admin = User.objects.create_superuser(
            username="platform-code-user", email="admin@example.test"
        )
        AccountOwnership.objects.create(
            user=admin,
            organization=None,
            login_email="admin@example.test",
            login_email_key="admin@example.test",
        )
        self.initiate("main", email="admin@example.test", host="momentumteam.app")
        self.assertEqual(self.confirm("momentumteam.app").status_code, 200)
        self.assertEqual(self.confirm("code-alpha.momentumteam.app").status_code, 302)

    def test_real_confirmation_view_accepts_a_valid_bound_code(self):
        self.initiate("main")
        request = self.request(
            "code-alpha.momentumteam.app",
            "/accounts/login/code/confirm/",
            {"code": "123456"},
        )
        login = unstash_login(request, peek=True)
        login.state["stages"]["login_by_code"]["data"]["code"] = "123456"
        stash_login(request, login)
        guarded_view = tenant_login_code_confirmation(confirm_login_code)
        with (
            allauth_context.request_context(request),
            patch(
                "allauth.account.internal.flows.login_by_code."
                "LoginCodeVerificationProcess.finish",
                return_value=HttpResponse("verified"),
            ) as finish,
        ):
            response = guarded_view(request)
        self.assertEqual(response.content, b"verified")
        finish.assert_called_once()

    def test_real_confirmation_view_rejects_resend_on_another_host(self):
        self.initiate("request")
        request = self.request(
            "code-beta.momentumteam.app",
            "/accounts/login/code/confirm/",
            {"action": "resend"},
        )
        guarded_view = tenant_login_code_confirmation(confirm_login_code)
        with (
            allauth_context.request_context(request),
            patch(
                "allauth.account.internal.flows.login_by_code."
                "LoginCodeVerificationProcess.resend"
            ) as resend,
        ):
            response = guarded_view(request)
        self.assertEqual(response.status_code, 302)
        resend.assert_not_called()
