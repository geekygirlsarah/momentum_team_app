from django.contrib import messages
from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Q
from django.db.transaction import TransactionManagementError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from organizations.login_client_ip import resolve_login_client_ip
from organizations.login_email_recovery import (
    RecoveryCodeDeliveryError,
    RecoveryNoticeDeliveryError,
    RecoveryWaitingPeriod,
    deliver_login_email_recovery_code,
    issue_login_email_recovery_code,
    request_login_email_recovery,
    review_login_email_recovery,
    start_self_service_login_email_change,
    verify_login_email_recovery,
)
from organizations.login_email_recovery_forms import (
    RecoveryCodeForm,
    SelfServiceRecoveryForm,
    StaffRecoveryRequestForm,
)
from organizations.login_rate_limit import LoginRateLimitExceeded
from organizations.models import (
    AccountOwnership,
    LoginEmailChangeRequest,
    UserOrganizationMembership,
)
from organizations.scoped_auth_views import ScopedAuthScopeMixin
from organizations.scoped_login_delivery import (
    LoginCodeDeliveryError,
    request_scoped_login_code,
)
from programs.permission_views import get_user_role

CURRENT_CHALLENGE_KEY = "login_recovery_current_challenge"
SELF_RECOVERY_ID_KEY = "login_recovery_self_request_id"
SELF_CHALLENGE_ID_KEY = "login_recovery_self_challenge_id"
STAFF_RECOVERY_ID_KEY = "login_recovery_staff_request_id"
STAFF_CHALLENGE_ID_KEY = "login_recovery_staff_challenge_id"


@method_decorator(never_cache, name="dispatch")
class ScopedLoginEmailRecoveryView(ScopedAuthScopeMixin, View):
    template_name = "organizations/login_email_recovery.html"
    recovery_url_name = "tenant_login_email_recovery"
    scope_label = "organization"

    def owner_organization_id(self, request):
        organization = getattr(request, "organization", None)
        return organization.pk if organization is not None else None

    def current_owner(self, request):
        if not request.user.is_authenticated:
            return None
        return AccountOwnership.objects.filter(
            user_id=request.user.pk,
            organization_id=self.owner_organization_id(request),
            login_email_verified_at__isnull=False,
        ).first()

    def can_manage_recovery(self, request):
        if not request.user.is_authenticated:
            return False
        if self.scope == "platform":
            return request.user.is_superuser
        organization = request.organization
        return (
            get_user_role(request.user, organization) == "LeadMentor"
            and UserOrganizationMembership.objects.filter(
                user_id=request.user.pk,
                organization_id=organization.pk,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )

    def staff_owners(self, request):
        active_memberships = UserOrganizationMembership.objects.filter(
            user_id=OuterRef("user_id"),
            organization_id=OuterRef("organization_id"),
            is_active=True,
        )
        owners = (
            AccountOwnership.objects.select_related("user", "organization")
            .filter(
                user__is_active=True,
                login_email__gt="",
                login_email_key__gt="",
            )
            .annotate(has_active_membership=Exists(active_memberships))
        )
        owner_search = request.GET.get("owner_search", "").strip()[:100]
        if not owner_search:
            return owners.none()
        owner_filter = (
            Q(user__username__icontains=owner_search)
            | Q(organization__name__icontains=owner_search)
            | Q(organization__subdomain__icontains=owner_search)
        )
        if owner_search.isdecimal() and len(owner_search) <= 19:
            owner_id = int(owner_search)
            if owner_id <= 9223372036854775807:
                owner_filter |= Q(pk=owner_id)
        owners = owners.filter(owner_filter)
        if self.scope == "tenant":
            owners = owners.filter(
                organization_id=request.organization.pk,
                organization__is_active=True,
                user__is_superuser=False,
                has_active_membership=True,
            )
        else:
            owners = owners.filter(
                Q(organization__isnull=True, user__is_superuser=True)
                | Q(
                    organization__is_active=True,
                    user__is_superuser=False,
                    has_active_membership=True,
                )
            )
        return owners.order_by("organization__name", "user__username", "pk")[:100]

    def pending_requests(self, request):
        requests = LoginEmailChangeRequest.objects.filter(
            status=LoginEmailChangeRequest.PENDING_REVIEW
        ).select_related("ownership__user", "ownership__organization", "requested_by")
        if self.scope == "tenant":
            requests = requests.filter(organization_id_snapshot=request.organization.pk)
        return requests.exclude(requested_by_id=request.user.pk).order_by(
            "created_at", "pk"
        )[:100]

    def render_recovery(
        self,
        request,
        *,
        self_form=None,
        self_code_form=None,
        staff_code_form=None,
        staff_form=None,
    ):
        owner_options = []
        pending_requests = []
        can_manage = self.can_manage_recovery(request)
        if can_manage:
            owners = self.staff_owners(request)
            owner_options = [
                (
                    owner.pk,
                    f"{owner.user.username} — "
                    f"{owner.organization.name if owner.organization_id else 'Platform'} "
                    f"(account {owner.pk})",
                )
                for owner in owners
            ]
            pending_requests = self.pending_requests(request)
        recovery_request_form = staff_form or StaffRecoveryRequestForm(
            ownership_choices=owner_options, prefix="staff_request"
        )
        return render(
            request,
            self.template_name,
            {
                "scope_label": self.scope_label,
                "recovery_url_name": self.recovery_url_name,
                "login_url_name": self.login_url_name,
                "has_verified_owner": self.current_owner(request) is not None,
                "has_current_challenge": bool(
                    request.session.get(CURRENT_CHALLENGE_KEY)
                ),
                "self_recovery_id": request.session.get(SELF_RECOVERY_ID_KEY),
                "self_challenge_id": request.session.get(SELF_CHALLENGE_ID_KEY),
                "staff_recovery_id": request.session.get(STAFF_RECOVERY_ID_KEY),
                "staff_challenge_id": request.session.get(STAFF_CHALLENGE_ID_KEY),
                "self_form": self_form
                or SelfServiceRecoveryForm(prefix="self_service"),
                "self_code_form": self_code_form
                or RecoveryCodeForm(prefix="self_recovery"),
                "staff_code_form": staff_code_form
                or RecoveryCodeForm(prefix="staff_recovery"),
                "staff_form": recovery_request_form,
                "can_manage_recovery": can_manage,
                "pending_requests": pending_requests,
                "owner_search": request.GET.get("owner_search", "").strip()[:100],
            },
        )

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect(reverse(self.login_url_name))
        return self.render_recovery(request)

    def post(self, request):
        if not request.user.is_authenticated:
            return redirect(reverse(self.login_url_name))
        action = request.POST.get("action")
        handlers = {
            "request_current_code": self.request_current_code,
            "start_self_service": self.start_self_service,
            "verify_self_service": self.verify_self_service,
            "resend_self_service": self.resend_self_service,
            "request_staff_recovery": self.request_staff_recovery,
            "review_staff_recovery": self.review_staff_recovery,
            "resend_staff_recovery": self.resend_staff_recovery,
            "verify_staff_recovery": self.verify_staff_recovery,
        }
        handler = handlers.get(action)
        if handler is None:
            messages.error(request, "Choose a recovery action and try again.")
            return self.render_recovery(request)
        return handler(request)

    def request_current_code(self, request):
        owner = self.current_owner(request)
        if owner is None:
            messages.error(request, "A verified scoped login address is required.")
            return redirect(self.recovery_url_name)
        try:
            challenge_id = request_scoped_login_code(
                request,
                owner.login_email,
                client_ip=resolve_login_client_ip(request),
            )
        except (
            LoginRateLimitExceeded,
            LoginCodeDeliveryError,
            PermissionDenied,
            TransactionManagementError,
            ValidationError,
            ValueError,
        ):
            messages.info(
                request,
                "If the current login address is eligible, a code will be sent.",
            )
            return redirect(self.recovery_url_name)
        request.session.pop(CURRENT_CHALLENGE_KEY, None)
        request.session[CURRENT_CHALLENGE_KEY] = str(challenge_id)
        messages.info(
            request,
            "If the current login address is eligible, a code will be sent.",
        )
        return redirect(self.recovery_url_name)

    def start_self_service(self, request):
        form = SelfServiceRecoveryForm(request.POST, prefix="self_service")
        if not form.is_valid():
            messages.error(request, "Enter a valid replacement address and code.")
            return self.render_recovery(request, self_form=form)
        current_challenge_id = request.session.get(CURRENT_CHALLENGE_KEY)
        if not current_challenge_id:
            messages.error(
                request, "Request a code at your current login address first."
            )
            return redirect(self.recovery_url_name)
        try:
            issued = start_self_service_login_email_change(
                request,
                current_challenge_id,
                form.cleaned_data["current_code"],
                form.cleaned_data["new_email"],
                client_ip=resolve_login_client_ip(request),
            )
            if issued is None:
                messages.error(request, "The recovery code is invalid or expired.")
                return redirect(self.recovery_url_name)
            request.session[SELF_RECOVERY_ID_KEY] = issued.recovery_id
            request.session[SELF_CHALLENGE_ID_KEY] = str(issued.challenge_id)
            request.session.pop(CURRENT_CHALLENGE_KEY, None)
            deliver_login_email_recovery_code(request, issued)
        except (
            LoginRateLimitExceeded,
            LoginCodeDeliveryError,
            PermissionDenied,
            RecoveryCodeDeliveryError,
            TransactionManagementError,
            ValidationError,
            ValueError,
        ):
            request.session.pop(SELF_CHALLENGE_ID_KEY, None)
            messages.error(
                request,
                "The address change could not be started. Request a new current-address code and try again.",
            )
            return redirect(self.recovery_url_name)
        messages.info(
            request,
            "If the replacement address is eligible, a verification code has been sent.",
        )
        return redirect(self.recovery_url_name)

    def resend_self_service(self, request):
        recovery_id = request.session.get(SELF_RECOVERY_ID_KEY)
        if not recovery_id:
            messages.error(request, "There is no active address change to verify.")
            return redirect(self.recovery_url_name)
        try:
            issued = issue_login_email_recovery_code(
                request, recovery_id, client_ip=resolve_login_client_ip(request)
            )
            if issued is None:
                messages.error(request, "The address change is no longer available.")
                request.session.pop(SELF_RECOVERY_ID_KEY, None)
                request.session.pop(SELF_CHALLENGE_ID_KEY, None)
                return redirect(self.recovery_url_name)
            deliver_login_email_recovery_code(request, issued)
        except (
            LoginRateLimitExceeded,
            PermissionDenied,
            RecoveryCodeDeliveryError,
            TransactionManagementError,
            ValidationError,
            ValueError,
        ):
            request.session.pop(SELF_CHALLENGE_ID_KEY, None)
            messages.error(
                request, "A verification code could not be sent. Try again later."
            )
            return redirect(self.recovery_url_name)
        request.session[SELF_CHALLENGE_ID_KEY] = str(issued.challenge_id)
        messages.info(request, "If the recovery is eligible, a new code has been sent.")
        return redirect(self.recovery_url_name)

    def verify_self_service(self, request):
        form = RecoveryCodeForm(request.POST, prefix="self_recovery")
        if not form.is_valid():
            messages.error(request, "Enter the six-digit verification code.")
            return self.render_recovery(request, self_code_form=form)
        recovery_id = request.session.get(SELF_RECOVERY_ID_KEY)
        challenge_id = request.session.get(SELF_CHALLENGE_ID_KEY)
        if not recovery_id or not challenge_id:
            messages.error(request, "The recovery code is invalid or expired.")
            return redirect(self.recovery_url_name)
        if not verify_login_email_recovery(
            request, recovery_id, challenge_id, form.cleaned_data["code"]
        ):
            messages.error(request, "The recovery code is invalid or expired.")
            return redirect(self.recovery_url_name)
        logout(request)
        messages.success(
            request,
            "The login address was updated. Sign in again using the verified replacement address.",
        )
        return redirect(reverse(self.login_url_name))

    def request_staff_recovery(self, request):
        owners = self.staff_owners(request) if self.can_manage_recovery(request) else []
        choices = [
            (
                owner.pk,
                f"{owner.user.username} — "
                f"{owner.organization.name if owner.organization_id else 'Platform'} "
                f"(account {owner.pk})",
            )
            for owner in owners
        ]
        form = StaffRecoveryRequestForm(
            request.POST, ownership_choices=choices, prefix="staff_request"
        )
        if not form.is_valid():
            messages.error(request, "Select an eligible account and a valid address.")
            return self.render_recovery(request, staff_form=form)
        try:
            request_login_email_recovery(
                request,
                form.cleaned_data["ownership_id"],
                form.cleaned_data["new_email"],
            )
        except (
            PermissionDenied,
            RecoveryNoticeDeliveryError,
            ValidationError,
            ValueError,
        ):
            messages.error(
                request,
                "The recovery request could not be submitted for independent review.",
            )
            return redirect(self.recovery_url_name)
        messages.success(request, "The request was submitted for independent review.")
        return redirect(self.recovery_url_name)

    def review_staff_recovery(self, request):
        recovery_id = request.POST.get("recovery_id")
        decision = request.POST.get("decision")
        if not recovery_id or decision not in ("approve", "reject"):
            messages.error(request, "The recovery review could not be completed.")
            return redirect(self.recovery_url_name)
        try:
            result = review_login_email_recovery(
                request,
                recovery_id,
                approve=decision == "approve",
                client_ip=resolve_login_client_ip(request),
            )
        except RecoveryWaitingPeriod as exc:
            request.session[STAFF_RECOVERY_ID_KEY] = str(exc.recovery_id)
            request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
            messages.success(
                request,
                "The request was approved. Its replacement code will be available after the 24-hour notice period.",
            )
            return redirect(self.recovery_url_name)
        try:
            if decision == "reject":
                if result is not False:
                    messages.error(
                        request, "The recovery request is no longer available."
                    )
                else:
                    messages.success(request, "The recovery request was rejected.")
                return redirect(self.recovery_url_name)
            if result is None:
                messages.error(request, "The recovery request is no longer available.")
                return redirect(self.recovery_url_name)
            request.session[STAFF_RECOVERY_ID_KEY] = result.recovery_id
            request.session[STAFF_CHALLENGE_ID_KEY] = str(result.challenge_id)
            deliver_login_email_recovery_code(request, result)
        except (
            LoginRateLimitExceeded,
            PermissionDenied,
            RecoveryCodeDeliveryError,
            TransactionManagementError,
            ValidationError,
            ValueError,
        ):
            request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
            messages.error(
                request, "The recovery request could not be reviewed or verified."
            )
            return redirect(self.recovery_url_name)
        messages.success(
            request,
            "The request was approved. The replacement address must be verified by code.",
        )
        return redirect(self.recovery_url_name)

    def resend_staff_recovery(self, request):
        recovery_id = request.session.get(STAFF_RECOVERY_ID_KEY)
        if not recovery_id:
            messages.error(request, "There is no approved recovery to verify.")
            return redirect(self.recovery_url_name)
        try:
            issued = issue_login_email_recovery_code(
                request, recovery_id, client_ip=resolve_login_client_ip(request)
            )
            if issued is None:
                messages.error(request, "The approved recovery is no longer available.")
                request.session.pop(STAFF_RECOVERY_ID_KEY, None)
                request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
                return redirect(self.recovery_url_name)
            deliver_login_email_recovery_code(request, issued)
        except RecoveryWaitingPeriod:
            request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
            messages.info(
                request,
                "The approved recovery remains on hold until the 24-hour notice period has elapsed.",
            )
            return redirect(self.recovery_url_name)
        except (
            LoginRateLimitExceeded,
            PermissionDenied,
            RecoveryCodeDeliveryError,
            TransactionManagementError,
            ValidationError,
            ValueError,
        ):
            request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
            messages.error(
                request, "A verification code could not be sent. Try again later."
            )
            return redirect(self.recovery_url_name)
        request.session[STAFF_CHALLENGE_ID_KEY] = str(issued.challenge_id)
        messages.info(request, "If the recovery is eligible, a new code has been sent.")
        return redirect(self.recovery_url_name)

    def verify_staff_recovery(self, request):
        form = RecoveryCodeForm(request.POST, prefix="staff_recovery")
        if not form.is_valid():
            messages.error(request, "Enter the six-digit verification code.")
            return self.render_recovery(request, staff_code_form=form)
        recovery_id = request.session.get(STAFF_RECOVERY_ID_KEY)
        challenge_id = request.session.get(STAFF_CHALLENGE_ID_KEY)
        if not recovery_id or not challenge_id:
            messages.error(request, "The recovery code is invalid or expired.")
            return redirect(self.recovery_url_name)
        if not verify_login_email_recovery(
            request, recovery_id, challenge_id, form.cleaned_data["code"]
        ):
            messages.error(request, "The recovery code is invalid or expired.")
            return redirect(self.recovery_url_name)
        request.session.pop(STAFF_RECOVERY_ID_KEY, None)
        request.session.pop(STAFF_CHALLENGE_ID_KEY, None)
        messages.success(request, "The replacement login address was verified.")
        return redirect(self.recovery_url_name)


class TenantLoginEmailRecoveryView(ScopedLoginEmailRecoveryView):
    scope = "tenant"
    login_url_name = "tenant_login"
    logout_url_name = "tenant_logout"
    default_success_url_name = "profile_dashboard"
    recovery_url_name = "tenant_login_email_recovery"
    scope_label = "organization"


class PlatformLoginEmailRecoveryView(ScopedLoginEmailRecoveryView):
    scope = "platform"
    login_url_name = "platform_admin:login"
    logout_url_name = "platform_admin:logout"
    default_success_url_name = "platform_admin:dashboard"
    recovery_url_name = "platform_admin:login_email_recovery"
    scope_label = "platform"
