import mimetypes
import os

import markdown as md
import nh3
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import (
    content_disposition_header,
    url_has_allowed_host_and_scheme,
)
from django.views import View
from django.views.decorators.cache import never_cache

from audit.events import AuditEvent
from audit.service import log_event
from programs.models import (
    MentorAgreement,
    MentorAgreementAcceptance,
    MentorAgreementSubmission,
)
from programs.permission_views import user_is_lead_mentor


def _render_agreement_markdown(content):
    rendered = md.markdown(content, extensions=["extra"])
    return nh3.clean(
        rendered,
        tags={
            "a",
            "blockquote",
            "br",
            "code",
            "del",
            "em",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "hr",
            "i",
            "li",
            "ol",
            "p",
            "pre",
            "strong",
            "table",
            "tbody",
            "td",
            "th",
            "thead",
            "tr",
            "ul",
        },
        attributes={"a": {"href", "title"}},
        url_schemes={"http", "https", "mailto"},
        link_rel="noopener noreferrer",
    )


def mentor_data_access_policy_view(request):
    """Display the current organization's active data access policy."""
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404

    adult = getattr(request.user, "adult_profile", None)
    if adult is not None and adult.organization_id != organization.pk:
        return HttpResponseForbidden("Forbidden")

    policy = MentorAgreement.get_active(
        slug="data-access-policy", organization=organization
    )
    if policy is None:
        raise Http404

    content_html = (
        _render_agreement_markdown(policy.content) if policy.content else None
    )
    return render(
        request,
        "mentor_data_access_policy.html",
        {"policy": policy, "content_html": content_html},
    )


def mentor_agreement_view(request):
    """Display all pending mentor agreements for the current user.

    GET:  Show every active agreement the user has not yet accepted.
    POST action=upload: Handle file upload for a specific agreement.
    POST action=agree: Record acceptances for all pending agreements, then
           redirect to the next URL (or dashboard).
    POST action=disagree: Log out and redirect to login.
    """
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404

    # Determine which agreements are still pending for this user
    adult = getattr(request.user, "adult_profile", None)
    if adult is not None and adult.organization_id != organization.pk:
        return HttpResponseForbidden("Forbidden")
    active = MentorAgreement.get_all_active(organization=organization)
    if adult is not None:
        accepted_ids = set(
            MentorAgreementAcceptance.objects.filter(
                organization=organization, adult=adult, agreement__in=active
            ).values_list("agreement_id", flat=True)
        )
        # Map agreement_id -> submission for PDF agreements
        submissions_by_agreement = {
            s.agreement_id: s
            for s in MentorAgreementSubmission.objects.filter(
                organization=organization, adult=adult, agreement__in=active
            )
        }
    else:
        accepted_ids = set()
        submissions_by_agreement = {}

    pending = [a for a in active if a.id not in accepted_ids]
    already_accepted = [a for a in active if a.id in accepted_ids]
    already_accepted_details = [
        {
            "agreement": agreement,
            "submission": submissions_by_agreement.get(agreement.id),
        }
        for agreement in already_accepted
    ]

    # Build pending details with content, document, and upload status
    pending_details = []
    for agreement in pending:
        content_html = None
        if agreement.content:
            content_html = _render_agreement_markdown(agreement.content)
        submission = submissions_by_agreement.get(agreement.id)
        pending_details.append(
            {
                "agreement": agreement,
                "content_html": content_html,
                "submission": submission,
                "needs_upload": bool(agreement.document),
            }
        )

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "upload" and adult is not None:
            return _handle_upload(request, adult, pending, pending_details)

        if action == "agree" and adult is not None:
            return _handle_agree(
                request,
                adult,
                pending,
                pending_details,
                already_accepted,
                submissions_by_agreement,
            )

        if action == "disagree":
            logout(request)
            messages.info(
                request,
                "You must agree to the required mentor agreements to access "
                "the portal. If you have questions, please contact a Lead Mentor.",
            )
            if getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
                return redirect("tenant_login")
            return redirect(settings.LOGIN_URL)

    return render(
        request,
        "mentor_agreement.html",
        {
            "pending_details": pending_details,
            "already_accepted": already_accepted,
            "already_accepted_details": already_accepted_details,
        },
    )


def _handle_agree(
    request, adult, pending, pending_details, already_accepted, submissions_by_agreement
):
    """Record acceptances for all pending agreements after verifying uploads."""
    if (
        MentorAgreementAcceptance.objects.filter(adult=adult, agreement__in=pending)
        .exclude(organization=request.organization)
        .exists()
    ):
        return HttpResponseForbidden("Forbidden")
    missing = [
        a.title for a in pending if a.document and a.id not in submissions_by_agreement
    ]

    if missing:
        messages.error(
            request,
            "Please upload signed copies for: " + ", ".join(missing) + ".",
        )
        return render(
            request,
            "mentor_agreement.html",
            {
                "pending_details": pending_details,
                "already_accepted": already_accepted,
                "already_accepted_details": [
                    {
                        "agreement": agreement,
                        "submission": submissions_by_agreement.get(agreement.id),
                    }
                    for agreement in already_accepted
                ],
            },
        )

    ip = request.META.get("REMOTE_ADDR")
    for agreement in pending:
        MentorAgreementAcceptance.objects.get_or_create(
            organization=request.organization,
            adult=adult,
            agreement=agreement,
            defaults={"ip_address": ip},
        )
    next_url = request.GET.get("next", reverse("profile_dashboard"))
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect(reverse("profile_dashboard"))


def _handle_upload(request, adult, pending, pending_details):
    """Handle file upload for a specific agreement."""
    agreement_id = request.POST.get("upload_agreement_id")
    agreement = next((a for a in pending if str(a.id) == str(agreement_id)), None)

    if agreement is None or not agreement.document:
        messages.error(request, "Invalid agreement for upload.")
        return redirect("mentor_agreement")

    # File input is named file_{{ agreement_id }}
    file_key = f"file_{agreement.id}"
    uploaded_file = request.FILES.get(file_key)

    if not uploaded_file:
        messages.error(request, "Please select a file to upload.")
        return redirect("mentor_agreement")

    submission, _created = MentorAgreementSubmission.objects.get_or_create(
        organization=request.organization, adult=adult, agreement=agreement
    )
    submission.file = uploaded_file
    try:
        submission.save()
    except SuspiciousFileOperation:
        messages.error(
            request,
            "The filename of your uploaded document is too long or contains "
            "invalid characters. Please rename the file and try again.",
        )
        return redirect("mentor_agreement")

    messages.success(request, f"Signed copy uploaded for {agreement.title}.")
    return redirect("mentor_agreement")


@method_decorator(never_cache, name="dispatch")
class MentorAgreementSubmissionDownloadView(LoginRequiredMixin, View):
    """Serve a signed agreement only to its owner or authorized org admins."""

    def get(self, request, pk):
        organization = getattr(request, "organization", None)
        if organization is None:
            raise Http404

        submission = get_object_or_404(
            MentorAgreementSubmission.objects.for_organization(organization)
            .select_related("adult", "agreement")
            .filter(
                adult__organization=organization,
                agreement__organization=organization,
            ),
            pk=pk,
        )
        adult = getattr(request.user, "adult_profile", None)
        is_owner = (
            adult is not None
            and adult.pk == submission.adult_id
            and adult.organization_id == organization.pk
        )
        if not (
            is_owner
            or request.user.is_superuser
            or user_is_lead_mentor(request.user, org=organization)
        ):
            raise Http404
        if not submission.file:
            raise Http404

        log_event(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            resource=submission,
            request=request,
            notes="Mentor agreement submission downloaded",
        )
        filename = os.path.basename(submission.file.name)
        content_type, _ = mimetypes.guess_type(filename)
        response = FileResponse(
            submission.file.open("rb"),
            content_type=content_type or "application/octet-stream",
        )
        response["Content-Disposition"] = content_disposition_header(True, filename)
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response
