from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.transaction import TransactionManagementError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from audit.events import AuditEvent
from audit.service import log_event

from .invitation_bootstrap import (
    InvitationDeliveryError,
    complete_invitation,
    issue_invitation_code,
)
from .login_client_ip import resolve_login_client_ip
from .login_rate_limit import LoginRateLimitExceeded
from .models import OrganizationInvitation


@method_decorator(never_cache, name="dispatch")
class AcceptInvitationView(View):
    """View allowing a user to review and accept an organization invitation."""

    template_name = "organizations/accept_invitation.html"
    challenge_session_key = "invitation_verification_challenge"

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        response["Referrer-Policy"] = "no-referrer"
        return response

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

    def get_invitation(self, request, token):
        invitation = get_object_or_404(OrganizationInvitation, token=token)
        if not invitation.is_valid():
            raise Http404("This invitation is invalid or has expired.")
        if settings.SCOPED_AUTH_ROUTES_ENABLED and (
            getattr(request, "organization", None) is None
            or request.organization.pk != invitation.organization_id
            or not request.organization.is_active
        ):
            raise Http404("This invitation is invalid or has expired.")
        return invitation

    def get(self, request, token):
        invitation = self.get_invitation(request, token)
        if not request.user.is_authenticated:
            if settings.SCOPED_AUTH_ROUTES_ENABLED and invitation.role == "LeadMentor":
                return render(
                    request,
                    self.template_name,
                    {
                        "invitation": invitation,
                        "organization": invitation.organization,
                        "bootstrap": True,
                        "has_pending_code": bool(
                            request.session.get(self.challenge_session_key)
                        ),
                        "login_continuation_url": self.login_continuation_url(request),
                    },
                )
            return self.redirect_to_login(request)

        email_matches = invitation.matches_user(request.user)

        return render(
            request,
            self.template_name,
            self.login_context(request, invitation, email_matches),
        )

    def post(self, request, token):
        invitation = self.get_invitation(request, token)
        if not request.user.is_authenticated:
            if settings.SCOPED_AUTH_ROUTES_ENABLED and invitation.role == "LeadMentor":
                action = request.POST.get("action")
                if action == "request_code":
                    try:
                        if not request.session.session_key:
                            request.session.create()
                        challenge = issue_invitation_code(
                            request,
                            invitation,
                            client_ip=resolve_login_client_ip(request),
                        )
                        request.session[self.challenge_session_key] = str(challenge)
                    except (
                        InvitationDeliveryError,
                        LoginRateLimitExceeded,
                        PermissionDenied,
                        TransactionManagementError,
                        ValidationError,
                        ValueError,
                    ):
                        request.session.pop(self.challenge_session_key, None)
                        messages.error(
                            request,
                            "Unable to send a verification code. Please try again later.",
                        )
                    else:
                        messages.info(
                            request,
                            "A verification code has been sent to the invitation address.",
                        )
                    return redirect(request.path)
                if action == "verify_code":
                    completed = complete_invitation(
                        request,
                        invitation,
                        request.session.get(self.challenge_session_key),
                        request.POST.get("code", "").strip(),
                    )
                    if completed:
                        request.session.pop(self.challenge_session_key, None)
                        messages.success(request, "Your invitation was accepted.")
                        return redirect("profile_dashboard")
                    messages.error(
                        request,
                        "Unable to accept this invitation. Check the code or sign in to your existing organization account.",
                    )
                    return redirect(request.path)
                messages.error(request, "Choose an invitation action.")
                return redirect(request.path)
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
