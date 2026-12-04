"""Staged tenant-aware OTP forms; not enabled in the live authentication flow."""

from allauth.account import app_settings
from allauth.account.adapter import get_adapter
from allauth.account.forms import LoginForm, RequestLoginCodeForm
from allauth.core import context, ratelimit

from organizations.account_lookup import (
    find_organization_login_account,
    find_platform_login_account,
)


class TenantRequestLoginCodeForm(RequestLoginCodeForm):
    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        if phone:
            raise get_adapter().validation_error("invalid_login")
        return phone

    def clean_email(self):
        email = self.cleaned_data["email"]
        if not email:
            return email

        request = context.request
        organization = getattr(request, "organization", None)
        if organization is not None:
            self._user = find_organization_login_account(email, organization)
        elif getattr(request, "_is_platform_domain", False):
            self._user = find_platform_login_account(email)
        else:
            self._user = None

        adapter = get_adapter()
        if not self._user and not app_settings.PREVENT_ENUMERATION:
            raise adapter.validation_error("unknown_email")
        if not ratelimit.consume(
            request, action="request_login_code", key=email.lower()
        ):
            raise adapter.validation_error("too_many_login_attempts")
        return email


class TenantLoginForm(LoginForm):
    def _clean_with_password(self, credentials):
        raise get_adapter(self.request).validation_error("invalid_login")

    def _clean_without_password(self, email, phone):
        if not email or phone:
            self.add_error("login", get_adapter().validation_error("invalid_login"))
            return self.cleaned_data

        form = TenantRequestLoginCodeForm({"email": email})
        if form.is_valid():
            self.user = form._user
        else:
            for error in form.errors.get("email", []):
                self.add_error("login", error)
        return self.cleaned_data

    def _login_by_code(self, request, redirect_url, credentials):
        from organizations.tenant_login_code import (
            bind_pending_login_code,
            check_login_code_selection,
        )

        check_login_code_selection(request, credentials.get("email"), self.user)
        response = super()._login_by_code(request, redirect_url, credentials)
        bind_pending_login_code(request)
        return response
