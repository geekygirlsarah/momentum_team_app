"""Root-domain tools for preparing separate platform and tenant accounts."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from organizations.account_transition import (
    convert_superuser_to_tenant,
    prepare_platform_account,
)
from organizations.models import Organization
from organizations.platform_views import SuperuserRequiredMixin


class PreparePlatformAccountForm(forms.Form):
    login_email = forms.EmailField(
        label="Platform login address",
        help_text=(
            "Where platform sign-in codes are sent. It can be the same inbox as "
            "your team account; platform and team sign-ins are kept separate."
        ),
    )
    confirmed_identity = forms.BooleanField(
        label="This address is mine and I want it to be a platform admin account."
    )


class ConvertTenantAccountForm(forms.Form):
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.none(),
        help_text="The team this account will belong to.",
    )
    login_email = forms.EmailField(
        label="Team login address",
        help_text="The email this account will receive team sign-in codes at.",
    )
    confirmed_identity = forms.BooleanField(
        label="I checked the account, its team, and its login address."
    )
    confirmed_quiescent = forms.BooleanField(
        label=(
            "No one is editing this account, its profiles, or memberships right "
            "now (for example an import or another browser tab)."
        )
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["organization"].queryset = Organization.objects.filter(
            memberships__user=user, is_active=True
        ).distinct()


@method_decorator(never_cache, name="dispatch")
class PreparePlatformAccountView(SuperuserRequiredMixin, View):
    template_name = "platform_admin/users/prepare_platform_account.html"

    def get(self, request):
        return render(
            request, self.template_name, {"form": PreparePlatformAccountForm()}
        )

    @method_decorator(sensitive_post_parameters("login_email"))
    def post(self, request):
        form = PreparePlatformAccountForm(request.POST)
        if form.is_valid():
            try:
                user = prepare_platform_account(
                    request, form.cleaned_data["login_email"]
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    f"Platform account #{user.pk} prepared. Its login address "
                    "must be verified after scoped authentication is enabled.",
                )
                return redirect("platform_admin:account_readiness")
        return render(request, self.template_name, {"form": form})


@method_decorator(never_cache, name="dispatch")
class ConvertTenantAccountView(SuperuserRequiredMixin, View):
    template_name = "platform_admin/users/convert_tenant_account.html"

    def get(self, request, pk):
        user = get_object_or_404(get_user_model(), pk=pk, is_superuser=True)
        return render(
            request,
            self.template_name,
            {
                "target_user": user,
                "form": ConvertTenantAccountForm(user=user),
                "scoped_auth_enabled": getattr(
                    settings, "SCOPED_AUTH_ROUTES_ENABLED", False
                ),
            },
        )

    @method_decorator(sensitive_post_parameters("login_email"))
    def post(self, request, pk):
        user = get_object_or_404(get_user_model(), pk=pk, is_superuser=True)
        form = ConvertTenantAccountForm(request.POST, user=user)
        if form.is_valid():
            try:
                convert_superuser_to_tenant(
                    request,
                    user.pk,
                    form.cleaned_data["organization"].pk,
                    form.cleaned_data["login_email"],
                    confirm_quiescent=form.cleaned_data["confirmed_quiescent"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    "Account converted. The initial tenant login address must "
                    "be verified before a scoped session can be issued.",
                )
                return redirect("platform_admin:account_readiness")
        return render(
            request,
            self.template_name,
            {
                "target_user": user,
                "form": form,
                "scoped_auth_enabled": getattr(
                    settings, "SCOPED_AUTH_ROUTES_ENABLED", False
                ),
            },
        )
