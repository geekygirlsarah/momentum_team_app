import logging
from urllib.parse import urlencode
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import SESSION_KEY, logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.transaction import TransactionManagementError
from django.http import HttpResponseNotFound
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache

from organizations.login_client_ip import ClientIPError, resolve_login_client_ip
from organizations.login_rate_limit import LoginRateLimitExceeded
from organizations.profile_bootstrap import PROFILE_SESSION_KEY, complete_profile_login
from organizations.scoped_login_delivery import (
    LoginCodeDeliveryError,
    request_scoped_login_code,
)
from organizations.scoped_login_forms import (
    ScopedLoginCodeForm,
    ScopedLoginRequestForm,
)
from organizations.scoped_login_session import complete_scoped_login

CHALLENGE_SESSION_KEY = "scoped_login_challenge_id"
NEXT_SESSION_KEY = "scoped_login_next"
# Set for every well-formed code request, whether or not a challenge was issued.
PENDING_SESSION_KEY = "scoped_login_pending_next"
logger = logging.getLogger(__name__)


class ScopedAuthScopeMixin:
    scope = "tenant"
    login_url_name = "tenant_login"
    logout_url_name = "tenant_logout"
    default_success_url_name = "profile_dashboard"

    def has_valid_scope(self, request):
        organization = getattr(request, "organization", None)
        if self.scope == "tenant":
            return bool(
                organization is not None
                and organization.pk is not None
                and organization.is_active
            )
        return organization is None and getattr(request, "_is_platform_domain", False)

    def dispatch(self, request, *args, **kwargs):
        if not getattr(
            settings, "SCOPED_AUTH_ROUTES_ENABLED", False
        ) or not self.has_valid_scope(request):
            return HttpResponseNotFound("Not Found")
        return super().dispatch(request, *args, **kwargs)

    def redirect_target(self, request, candidate=None):
        if candidate and url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return candidate
        return reverse(self.default_success_url_name)

    def login_location(self, next_url):
        return f"{reverse(self.login_url_name)}?{urlencode({'next': next_url})}"


@method_decorator(never_cache, name="dispatch")
class ScopedLoginView(ScopedAuthScopeMixin, View):
    template_name = "organizations/scoped_login.html"
    scope_label = "organization"

    def log_outcome(self, request, outcome, *, limit="none"):
        organization = getattr(request, "organization", None)
        logger.info(
            "scoped_login outcome=%s trace_id=%s scope=%s organization_id=%s limit=%s",
            outcome,
            request._scoped_login_trace_id,
            self.scope,
            getattr(organization, "pk", None),
            limit,
        )

    def get_context(
        self,
        request,
        *,
        request_form=None,
        code_form=None,
        next_url=None,
    ):
        next_url = next_url or self.redirect_target(request, request.GET.get("next"))
        return {
            "scope_label": self.scope_label,
            "request_form": request_form or ScopedLoginRequestForm(),
            "code_form": code_form or ScopedLoginCodeForm(),
            "has_pending_code": PENDING_SESSION_KEY in request.session,
            "has_authenticated_session": (
                request.user.is_authenticated or SESSION_KEY in request.session
            ),
            "login_url_name": self.login_url_name,
            "logout_url_name": self.logout_url_name,
            "next_url": next_url,
            "reauth_login_url": self.login_location(next_url),
        }

    def render_login(
        self,
        request,
        *,
        request_form=None,
        code_form=None,
        next_url=None,
    ):
        return render(
            request,
            self.template_name,
            self.get_context(
                request,
                request_form=request_form,
                code_form=code_form,
                next_url=next_url,
            ),
        )

    def get(self, request):
        return self.render_login(request)

    def post(self, request):
        request._scoped_login_trace_id = uuid4().hex
        if request.user.is_authenticated or SESSION_KEY in request.session:
            self.log_outcome(request, "already_authenticated")
            messages.error(request, "Sign out before starting a new login.")
            return self.render_login(request)

        action = request.POST.get("action")
        if action == "request_code":
            return self.request_code(request)
        if action == "verify_code":
            return self.verify_code(request)
        self.log_outcome(request, "invalid_action")
        messages.error(request, "Choose a login action and try again.")
        return self.render_login(request)

    def request_code(self, request):
        # A new request replaces any pending login, even if it fails.
        for key in (
            CHALLENGE_SESSION_KEY,
            NEXT_SESSION_KEY,
            PENDING_SESSION_KEY,
            PROFILE_SESSION_KEY,
        ):
            request.session.pop(key, None)
        form = ScopedLoginRequestForm(request.POST)
        next_url = self.redirect_target(request, request.POST.get("next"))
        if not form.is_valid():
            self.log_outcome(request, "invalid_email_format")
            messages.error(request, "Enter a valid email address to continue.")
            return self.render_login(request, request_form=form, next_url=next_url)

        request.session[PENDING_SESSION_KEY] = next_url
        try:
            if not request.session.session_key:
                request.session.create()
            challenge_id = request_scoped_login_code(
                request,
                form.cleaned_data["email"],
                client_ip=resolve_login_client_ip(request),
            )
        except ClientIPError:
            self.log_outcome(request, "client_ip_unavailable")
        except LoginRateLimitExceeded as exc:
            if exc.ip_limited and exc.email_limited:
                limit = "ip_and_email"
            elif exc.ip_limited:
                limit = "ip"
            elif exc.email_limited:
                limit = "email"
            else:
                limit = "unspecified"
            self.log_outcome(request, "rate_limited", limit=limit)
        except LoginCodeDeliveryError:
            self.log_outcome(request, "delivery_failed")
        except TransactionManagementError:
            self.log_outcome(request, "transaction_unavailable")
        except (ValidationError, ValueError):
            self.log_outcome(request, "request_rejected")
        else:
            request.session[CHALLENGE_SESSION_KEY] = str(challenge_id)
            request.session[NEXT_SESSION_KEY] = next_url
            request.session.save()
            self.log_outcome(request, "challenge_issued")

        messages.info(
            request,
            "If you're eligible, a login code will be sent. "
            "Check your email or try again later.",
        )
        return redirect(self.login_location(next_url))

    def verify_code(self, request):
        form = ScopedLoginCodeForm(request.POST)
        next_url = self.redirect_target(
            request,
            request.session.get(NEXT_SESSION_KEY)
            or request.session.get(PENDING_SESSION_KEY),
        )
        challenge_id = request.session.get(CHALLENGE_SESSION_KEY)
        if not form.is_valid():
            self.log_outcome(request, "invalid_code_format")
            messages.error(request, "The login code is invalid or expired.")
            return self.render_login(request, code_form=form, next_url=next_url)
        if not challenge_id:
            self.log_outcome(request, "no_pending_challenge")
            messages.error(request, "The login code is invalid or expired.")
            return redirect(self.login_location(next_url))

        try:
            profile = request.session.get(PROFILE_SESSION_KEY)
            if profile and profile[0] == str(challenge_id):
                completed = complete_profile_login(
                    request, challenge_id, form.cleaned_data["code"]
                )
            else:
                completed = complete_scoped_login(
                    request, challenge_id, form.cleaned_data["code"]
                )
        except PermissionDenied:
            completed = False
        if not completed:
            self.log_outcome(request, "verification_rejected")
            messages.error(request, "The login code is invalid or expired.")
            return redirect(self.login_location(next_url))

        request.session.pop(CHALLENGE_SESSION_KEY, None)
        request.session.pop(NEXT_SESSION_KEY, None)
        request.session.pop(PENDING_SESSION_KEY, None)
        request.session.pop(PROFILE_SESSION_KEY, None)
        self.log_outcome(request, "verification_succeeded")
        return redirect(next_url)


@method_decorator(never_cache, name="dispatch")
class ScopedLogoutView(ScopedAuthScopeMixin, View):
    def post(self, request):
        target = self.redirect_target(request, request.POST.get("next"))
        logout(request)
        return redirect(target)
