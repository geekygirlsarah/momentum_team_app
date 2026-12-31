"""Step 10: post-approval signed-document download + upload."""

from __future__ import annotations

import logging
import mimetypes
import os
import time

from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import SuspiciousFileOperation
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import content_disposition_header
from django.views import View
from django.views.decorators.cache import never_cache

from programs.constants import OTP_TTL_SECONDS
from programs.models import ProgramDocument

from ..forms import DocumentSubmissionForm, OtpVerifyForm
from ..identity_sync import touch_identity_proposal_baselines
from ..models import Application, ApplicationDocumentSubmission, generate_otp_code
from ..rate_limiting import check_otp_send_limit, check_otp_verify_limit
from ..services import (
    document_recipient,
    has_required_application_documents,
    required_application_documents_complete,
    send_otp_email,
)
from .utils import (
    TOTAL_STEPS,
    _get_application_or_404,
    _redirect_to_current_step,
    _require_organization,
)

logger = logging.getLogger(__name__)


def _document_access_session_key(application):
    return f"application_document_access:{application.organization_id}:{application.application_id}"


def _document_challenge_session_key(application):
    return f"application_document_challenge:{application.organization_id}:{application.application_id}"


def _has_applicant_document_access(request, application):
    access = request.session.get(_document_access_session_key(application))
    recipient = document_recipient(application)
    return bool(
        recipient
        and isinstance(access, dict)
        and access.get("organization_id") == application.organization_id
        and access.get("email") == recipient
        and access.get("expires_at", 0) > int(time.time())
    )


def _document_status_allowed(application):
    return application.status in (
        Application.Status.APPROVED,
        Application.Status.APPROVED_SIGNED,
    ) or (
        application.status == Application.Status.SUBMITTED and not application.is_mentor
    )


def application_document_file_response(submission):
    if not submission.file:
        raise Http404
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


@method_decorator(never_cache, name="dispatch")
class Step10DocumentsView(View):
    template_name = "applications/step10_documents.html"

    def get(self, request, application_id: str):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if not application.program_id:
            raise Http404
        guard = self._document_access_redirect(application)
        if guard is not None:
            return guard
        if not _has_applicant_document_access(request, application):
            return redirect(
                "apply_step10_document_access",
                application_id=application.application_id,
            )
        return self._render(request, application, DocumentSubmissionForm())

    def post(self, request, application_id: str):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if not application.program_id:
            raise Http404
        guard = self._document_access_redirect(application)
        if guard is not None:
            return guard
        if not _has_applicant_document_access(request, application):
            return redirect(
                "apply_step10_document_access",
                application_id=application.application_id,
            )

        doc_id = request.POST.get("document_id")
        form = DocumentSubmissionForm(request.POST, request.FILES)
        if not form.is_valid():
            return self._render(request, application, form, focus_doc_id=doc_id)

        using = application._state.db
        try:
            with transaction.atomic(using=using):
                current = get_object_or_404(
                    Application.objects.using(using)
                    .for_organization(organization)
                    .select_for_update()
                    .filter(superseded_at__isnull=True),
                    pk=application.pk,
                )
                guard = self._document_access_redirect(current)
                if guard is not None:
                    return guard
                if not current.program_id:
                    raise Http404
                if not _has_applicant_document_access(request, current):
                    return redirect(
                        "apply_step10_document_access",
                        application_id=current.application_id,
                    )

                document = (
                    ProgramDocument.objects.filter(
                        pk=doc_id,
                        program_id=current.program_id,
                        program__organization=organization,
                        is_active=True,
                    ).first()
                    if doc_id
                    else None
                )
                if document is None:
                    messages.error(
                        request, "We couldn't find that document. Please try again."
                    )
                    return redirect(
                        "apply_step10", application_id=current.application_id
                    )

                submission, created = (
                    ApplicationDocumentSubmission.objects.get_or_create(
                        application=current,
                        document=document,
                        defaults={"organization": organization},
                    )
                )
                if not created and submission.organization_id != organization.pk:
                    messages.error(
                        request,
                        "This document submission has inconsistent organization ownership and cannot be changed.",
                    )
                    return redirect(
                        "apply_step10", application_id=current.application_id
                    )
                submission.file = form.cleaned_data["file"]
                submission.save()

                current.applicant_progress_at = timezone.now()
                update_fields = ["applicant_progress_at", "updated_at"]
                if (
                    current.status == Application.Status.APPROVED
                    and has_required_application_documents(current)
                    and required_application_documents_complete(current)
                ):
                    # Preserve the legacy post-approval upload transition for
                    # applications approved before the required-document gate.
                    current.status = Application.Status.APPROVED_SIGNED
                    update_fields.append("status")
                current.save(update_fields=update_fields)
                if current.profile_workflow_version == 1:
                    touch_identity_proposal_baselines(current, using=using)
                application = current
        except SuspiciousFileOperation:
            messages.error(
                request,
                "The filename of your uploaded document is too long or contains invalid characters. "
                "Please rename the file to something shorter and try again.",
            )
            return self._render(request, application, form, focus_doc_id=doc_id)

        messages.success(
            request,
            f"Uploaded signed copy of “{document.name}”. Thank you!",
        )
        return redirect("apply_step10", application_id=application.application_id)

    def _document_access_redirect(self, application: Application):
        """Allow submitted student/parent applications and legacy approvals."""
        if not _document_status_allowed(application):
            # Send them somewhere sensible: their current step, or the
            # post-submit confirmation page if they've already submitted.
            return _redirect_to_current_step(application)
        return None

    def _render(self, request, application, form, focus_doc_id=None):
        organization = _require_organization(request)
        documents = list(
            ProgramDocument.objects.filter(
                program=application.program,
                program__organization=organization,
                is_active=True,
            ).order_by("display_order", "name")
        )
        submissions_by_doc = {
            s.document_id: s
            for s in ApplicationDocumentSubmission.objects.for_organization(
                organization
            )
            .filter(
                application=application,
                document__program=application.program,
                document__program__organization=organization,
            )
            .select_related("document")
        }
        rows = []
        all_required_done = True
        for doc in documents:
            submission = submissions_by_doc.get(doc.pk)
            if doc.is_required and (submission is None or not submission.file):
                all_required_done = False
            rows.append({"document": doc, "submission": submission})
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "rows": rows,
                "all_required_done": all_required_done,
                "has_required_documents": has_required_application_documents(
                    application
                ),
                "focus_doc_id": focus_doc_id,
                "awaiting_review": application.status == Application.Status.SUBMITTED,
                "current_step": 10,
                "total_steps": TOTAL_STEPS,
            },
        )


@method_decorator(never_cache, name="dispatch")
class Step10DocumentDownloadView(View):
    def get(self, request, application_id: str, document_id: int):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if not application.program_id or not _document_status_allowed(application):
            raise Http404
        if not _has_applicant_document_access(request, application):
            return redirect(
                "apply_step10_document_access",
                application_id=application.application_id,
            )

        document = get_object_or_404(
            ProgramDocument.objects.filter(
                program=application.program,
                program__organization=organization,
                is_active=True,
            ),
            pk=document_id,
        )
        submission = get_object_or_404(
            ApplicationDocumentSubmission.objects.for_organization(organization).filter(
                application=application,
                document=document,
                document__program__organization=organization,
            )
        )
        return application_document_file_response(submission)


@method_decorator(never_cache, name="dispatch")
class Step10DocumentAccessView(View):
    template_name = "applications/document_access.html"

    def get(self, request, application_id: str):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if not _document_status_allowed(application):
            raise Http404
        if not document_recipient(application):
            return self._render(
                request, application, OtpVerifyForm(), missing_email=True
            )
        if _has_applicant_document_access(request, application):
            return redirect("apply_step10", application_id=application.application_id)
        return self._render(request, application, OtpVerifyForm())

    def post(self, request, application_id: str):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if not _document_status_allowed(application):
            raise Http404

        recipient = document_recipient(application)
        if not recipient:
            return self._render(
                request, application, OtpVerifyForm(), missing_email=True
            )

        if request.POST.get("action") == "send":
            rate_limited = check_otp_send_limit(request, recipient)
            if rate_limited is not None:
                return rate_limited
            code = generate_otp_code()
            try:
                send_otp_email(application, code, request=request, recipient=recipient)
            except Exception:
                logger.exception(
                    "Failed to send document verification code for application %s",
                    application.application_id,
                )
                messages.error(
                    request,
                    "We couldn't send a verification code. Please try again later.",
                )
                return self._render(request, application, OtpVerifyForm())
            request.session[_document_challenge_session_key(application)] = {
                "organization_id": application.organization_id,
                "email": recipient,
                "code_hash": make_password(code),
                "attempts": 0,
                "expires_at": int(time.time()) + OTP_TTL_SECONDS,
            }
            messages.info(
                request,
                "A verification code was sent to the parent or guardian email on the application.",
            )
            return redirect(
                "apply_step10_document_access",
                application_id=application.application_id,
            )

        pending = request.session.get(_document_challenge_session_key(application))
        form = OtpVerifyForm(request.POST)
        if not (
            isinstance(pending, dict)
            and pending.get("organization_id") == application.organization_id
            and pending.get("email") == recipient
            and pending.get("expires_at", 0) > int(time.time())
            and pending.get("code_hash")
        ):
            messages.error(request, "Please request a new verification code.")
            request.session.pop(_document_challenge_session_key(application), None)
            return self._render(request, application, form)

        rate_limited = check_otp_verify_limit(request, application.application_id)
        if rate_limited is not None:
            return rate_limited
        if not form.is_valid():
            return self._render(request, application, form)

        pending["attempts"] = pending.get("attempts", 0) + 1
        if pending["attempts"] > 10:
            request.session.pop(_document_challenge_session_key(application), None)
            messages.error(
                request, "Too many incorrect attempts. Please request a new code."
            )
            return self._render(request, application, form)
        if not check_password(form.cleaned_data["code"], pending["code_hash"]):
            request.session[_document_challenge_session_key(application)] = pending
            messages.error(
                request,
                "That code is invalid or expired. Please request a new code and try again.",
            )
            return self._render(request, application, form)

        request.session.cycle_key()
        request.session[_document_access_session_key(application)] = {
            "organization_id": application.organization_id,
            "email": recipient,
            "expires_at": int(time.time()) + OTP_TTL_SECONDS,
        }
        request.session.pop(_document_challenge_session_key(application), None)
        return redirect("apply_step10", application_id=application.application_id)

    def _render(self, request, application, form, missing_email=False):
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "missing_email": missing_email,
                "current_step": 10,
                "total_steps": TOTAL_STEPS,
            },
            status=400 if missing_email else 200,
        )
