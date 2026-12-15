from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from audit.events import AuditEvent
from audit.service import log_event

from .models import OrganizationInvitation


class AcceptInvitationView(View):
    """View allowing a user to review and accept an organization invitation."""

    template_name = "organizations/accept_invitation.html"

    def login_continuation_url(self, request):
        login_url = (
            reverse("tenant_login")
            if settings.SCOPED_AUTH_ROUTES_ENABLED
            else "/accounts/login/"
        )
        continuation = urlencode({"next": request.get_full_path()})
        return f"{login_url}?{continuation}"

    def login_context(self, request, invitation, email_matches):
        return {
            "invitation": invitation,
            "organization": invitation.organization,
            "email_matches": email_matches,
            "login_continuation_url": self.login_continuation_url(request),
            "logout_url_name": (
                "tenant_logout"
                if settings.SCOPED_AUTH_ROUTES_ENABLED
                else "account_logout"
            ),
        }

    def redirect_to_login(self, request):
        return redirect(self.login_continuation_url(request))

    def get_invitation(self, token):
        invitation = get_object_or_404(OrganizationInvitation, token=token)
        if not invitation.is_valid():
            raise Http404("This invitation is invalid or has expired.")
        return invitation

    def get(self, request, token):
        invitation = self.get_invitation(token)
        if not request.user.is_authenticated:
            return self.redirect_to_login(request)

        email_matches = invitation.matches_user(request.user)

        return render(
            request,
            self.template_name,
            self.login_context(request, invitation, email_matches),
        )

    def post(self, request, token):
        invitation = self.get_invitation(token)
        if not request.user.is_authenticated:
            return self.redirect_to_login(request)

        if not invitation.matches_user(request.user):
            messages.error(
                request,
                "This invitation requires a verified login identity for this organization. "
                "Use the approved account for this organization to accept it.",
            )
            return render(
                request,
                self.template_name,
                self.login_context(request, invitation, False),
            )

        try:
            invitation.accept(request.user)
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=request.user,
                organization=invitation.organization,
                notes=f"User {request.user} accepted invitation for role {invitation.role} in {invitation.organization.name}.",
            )
            messages.success(
                request,
                f"You have joined {invitation.organization.name} as {invitation.get_role_display()}!",
            )
            request.session["active_organization_id"] = invitation.organization_id
            return redirect("profile_dashboard")
        except ValueError as e:
            messages.error(request, str(e))
            return redirect("home")
