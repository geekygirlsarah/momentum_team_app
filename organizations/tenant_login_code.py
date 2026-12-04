"""Staged host-bound login-code initiation and confirmation; not enabled."""

import logging
from functools import wraps

from allauth.account.internal.stagekit import clear_login, stash_login, unstash_login
from allauth.account.internal.userkit import user_id_to_str
from allauth.account.views import RequestLoginCodeView
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache

from organizations.account_lookup import (
    find_organization_login_account,
    find_platform_login_account,
)

logger = logging.getLogger(__name__)
_SCOPE_KEY = "tenant_login_scope"


def _scope(request):
    organization = getattr(request, "organization", None)
    if organization is not None and organization.pk is not None:
        return {"host": request.get_host().lower(), "organization_id": organization.pk}
    if organization is None and getattr(request, "_is_platform_domain", False):
        return {"host": request.get_host().lower(), "organization_id": None}
    return None


def _matches_account(request, email, user):
    organization = getattr(request, "organization", None)
    if organization is not None:
        selected = find_organization_login_account(email, organization)
    else:
        selected = find_platform_login_account(email)
    return selected == user


def check_login_code_selection(request, email, user):
    if not _scope(request) or not email or not _matches_account(request, email, user):
        raise PermissionDenied("Login-code account or host is no longer valid.")


def bind_pending_login_code(request):
    login = unstash_login(request, peek=True)
    if login is None or not _pending_login_matches(
        request, login, require_binding=False
    ):
        clear_login(request)
        raise PermissionDenied("Cannot bind this login-code request.")
    login.state[_SCOPE_KEY] = _scope(request)
    stash_login(request, login)


def _pending_login_matches(request, login, *, require_binding):
    scope = _scope(request)
    if scope is None or (require_binding and login.state.get(_SCOPE_KEY) != scope):
        return False
    stages = login.state.get("stages", {})
    if not isinstance(stages, dict) or stages.get("current") != "login_by_code":
        return False
    stage = stages.get("login_by_code", {})
    if not isinstance(stage, dict):
        return False
    data = stage.get("data", {})
    if not isinstance(data, dict):
        return False
    email = data.get("email")
    if not isinstance(email, str) or not email or email != login.email:
        return False
    expected_user_id = user_id_to_str(login.user) if login.user else None
    if data.get("user_id") != expected_user_id:
        return False
    return _matches_account(request, email, login.user)


def tenant_login_code_confirmation(view):
    """Guard the allauth confirmation view, including GET, verify, and resend."""

    @never_cache
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        login = unstash_login(request, peek=True)
        if login is None or not _pending_login_matches(
            request, login, require_binding=True
        ):
            clear_login(request)
            logger.warning("Denied an unbound or invalid login-code continuation.")
            return redirect("account_login")
        return view(request, *args, **kwargs)

    return wrapped


class TenantRequestLoginCodeView(RequestLoginCodeView):
    """Staged replacement for the separate allauth code-request view."""

    def get_form_class(self):
        from organizations.tenant_login_forms import TenantRequestLoginCodeForm

        return TenantRequestLoginCodeForm

    def form_valid(self, form):
        check_login_code_selection(
            self.request, form.cleaned_data.get("email"), form._user
        )
        response = super().form_valid(form)
        bind_pending_login_code(self.request)
        return response
