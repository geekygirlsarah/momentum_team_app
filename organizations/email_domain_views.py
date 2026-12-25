from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View

from audit.events import AuditEvent
from audit.service import log_event
from organizations.models import Organization, OrganizationEmailDomain
from organizations.platform_views import SuperuserRequiredMixin
from programs.permission_views import LeadMentorRequiredMixin


def _audit(request, domain, before, notes):
    if (
        log_event(
            request=request,
            event=AuditEvent.ORGANIZATION_UPDATED,
            resource=domain,
            organization=domain.organization,
            before={"status": before},
            after={"status": domain.status, "hostname": domain.hostname},
            notes=notes,
        )
        is None
    ):
        raise RuntimeError("Sending domain audit logging failed.")


class EmailSendingDomainRequestView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    def post(self, request):
        organization = getattr(request, "organization", None)
        if organization is None or getattr(request, "_is_platform_domain", False):
            raise Http404
        domain = OrganizationEmailDomain(
            organization=organization,
            hostname=request.POST.get("hostname", ""),
            requested_by=request.user,
        )
        try:
            with transaction.atomic():
                domain.save()
                _audit(request, domain, None, "Sending domain requested.")
        except (ValidationError, IntegrityError):
            messages.error(
                request,
                "Enter a valid hostname not already requested by your organization.",
            )
        else:
            messages.success(request, "Sending domain requested for manual review.")
        return redirect(reverse("portal_settings") + "?tab=email")


class PlatformEmailSendingDomainActionView(SuperuserRequiredMixin, View):
    def post(self, request, pk, domain_pk):
        if not getattr(request, "_is_platform_domain", False):
            raise Http404
        organization = get_object_or_404(Organization, pk=pk)
        try:
            with transaction.atomic():
                domain = get_object_or_404(
                    OrganizationEmailDomain.objects.for_organization(
                        organization
                    ).select_for_update(),
                    pk=domain_pk,
                )
                before = domain.status
                action = request.POST.get("action")
                if action == "approve" and before != domain.STATUS_APPROVED:
                    confirmations = (
                        "confirm_tenant_authorization",
                        "confirm_tosend_verification",
                        "confirm_sending_key_permission",
                    )
                    if not all(
                        request.POST.get(key) in ("on", "1", "true")
                        for key in confirmations
                    ):
                        messages.error(
                            request,
                            "Confirm tenant authorization, toSend verification, and sending-key permission.",
                        )
                    elif not organization.is_active:
                        messages.error(
                            request,
                            "Activate the organization before approving its sending domain.",
                        )
                    else:
                        domain.status = domain.STATUS_APPROVED
                        domain.approved_by = request.user
                        domain.approved_at = timezone.now()
                        domain.save(
                            update_fields=["status", "approved_by", "approved_at"]
                        )
                        _audit(
                            request,
                            domain,
                            before,
                            "Operator confirmed tenant authorization, toSend verification, and sending-key permission.",
                        )
                        messages.success(request, "Sending domain approved.")
                elif action == "disable" and before != domain.STATUS_DISABLED:
                    domain.status = domain.STATUS_DISABLED
                    domain.save(update_fields=["status"])
                    _audit(request, domain, before, "Sending domain disabled.")
                    messages.success(request, "Sending domain disabled.")
                elif action in ("approve", "disable"):
                    messages.info(request, "Sending domain is already in that state.")
                else:
                    messages.error(request, "Unknown sending domain action.")
        except (ValidationError, IntegrityError):
            messages.error(
                request,
                "Sending domain could not be approved; it may already be approved for another organization.",
            )
        return redirect(
            reverse("platform_admin:organization_detail", kwargs={"pk": pk})
            + "#sending-domains"
        )
