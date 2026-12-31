"""Step 1: welcome, resume, and post-submit confirmation views."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from audit.events import AuditEvent
from audit.service import log_event
from programs.models import Adult, Student

from ..forms import ResumeApplicationForm
from ..identity_sync import delete_orphaned_incomplete_profiles
from ..models import Application, ApplicationGuardianDraft, ApplicationStudentDraft
from ..services import (
    PENDING_STATUSES,
    applications_for_user,
    get_program_buckets,
    has_required_application_documents,
    required_application_documents_complete,
)
from .browser import _require_browser_access, _start_bootstrap
from .steps_student import _present_guardian_draft
from .utils import (
    TOTAL_STEPS,
    _auto_authorize_handoff,
    _get_application_or_404,
    _is_mentor,
    _mentor_progress,
    _redirect_to_current_step,
    _require_organization,
)


@method_decorator(never_cache, name="dispatch")
class WelcomeView(View):
    """Step 1: welcome page. Lets the user start a new application or resume one."""

    template_name = "applications/step1_welcome.html"

    def get(self, request):
        organization = _require_organization(request)
        future_programs, _, _ = get_program_buckets(organization)
        return render(
            request,
            self.template_name,
            {
                "resume_form": ResumeApplicationForm(organization=organization),
                "future_programs": future_programs,
                "current_step": 1,
                "total_steps": TOTAL_STEPS,
                "application": None,
            },
        )

    def post(self, request):
        # POST on Step 1 means "start a new application".
        organization = _require_organization(request)
        application = Application.objects.create(
            organization=organization, profile_workflow_version=1
        )
        _start_bootstrap(request, application)
        return redirect("apply_step2", application_id=application.application_id)


@method_decorator(never_cache, name="dispatch")
class ResumeView(View):
    """Handle the resume form on Step 1."""

    template_name = "applications/step1_welcome.html"

    def post(self, request):
        organization = _require_organization(request)
        form = ResumeApplicationForm(request.POST, organization=organization)
        if not form.is_valid():
            future_programs, _, _ = get_program_buckets(organization)
            return render(
                request,
                self.template_name,
                {
                    "resume_form": form,
                    "future_programs": future_programs,
                    "current_step": 1,
                    "total_steps": TOTAL_STEPS,
                    "resume_error": True,
                    "application": None,
                },
            )
        application = _get_application_or_404(
            form.cleaned_data["application_id"], organization
        )
        messages.info(
            request,
            f"Welcome back! Resuming application {application.application_id}.",
        )
        return _redirect_to_current_step(application)


@method_decorator(never_cache, name="dispatch")
class ResumeLinkView(View):
    """Direct link from the welcome email — drop straight into the wizard."""

    def get(self, request, application_id: str, token: str = None):
        application = _get_application_or_404(application_id, request.organization)
        if token and application.handoff_token and token == application.handoff_token:
            # Store the token in the session to authorize access to handed-off steps.
            request.session[f"handoff_token_{application.application_id}"] = token
        return _redirect_to_current_step(application)


@method_decorator(never_cache, name="dispatch")
class ContinueView(View):
    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        # Let a logged-in parent whose email matches the handoff recipient
        # resume an AWAITING_PARENT application from their dashboard.
        _auto_authorize_handoff(request, application)
        if not application.email_is_verified:
            if _is_mentor(application):
                return redirect(
                    "apply_step3", application_id=application.application_id
                )
            return redirect("apply_step4", application_id=application.application_id)
        # Land them on the highest step they've reached so far (>= 5).
        application.current_step = max(application.current_step, 5)
        application.save(update_fields=["current_step", "updated_at"])
        return _redirect_to_current_step(application)


@method_decorator(never_cache, name="dispatch")
class ApplicationWithdrawView(LoginRequiredMixin, View):
    """Applicant-facing two-step withdraw (permanent delete).

    Only the person tied to the application by email (see
    ``applications_for_user``) may withdraw it, and only while its status is
    still pending (not converted or declined). GET shows a confirmation
    page; POST performs the delete.
    """

    template_name = "applications/withdraw.html"

    def _get_application(self, request, application_id: str):
        organization = _require_organization(request)
        application = _get_application_or_404(application_id, organization)
        if application.status not in PENDING_STATUSES:
            messages.error(
                request,
                "That application can no longer be withdrawn.",
            )
            return None
        if application not in applications_for_user(
            request.user, organization=organization
        ):
            messages.error(
                request,
                "You are not allowed to withdraw that application.",
            )
            return None
        if application.document_submissions.exclude(
            organization_id=organization.pk,
            document__program__organization=organization,
        ).exists():
            messages.error(
                request,
                "This application has an inconsistent document record and cannot be withdrawn.",
            )
            return None
        return application

    def get(self, request, application_id: str):
        application = self._get_application(request, application_id)
        if application is None:
            return redirect("profile_dashboard")
        return render(request, self.template_name, {"application": application})

    def post(self, request, application_id: str):
        application = self._get_application(request, application_id)
        if application is None:
            return redirect("profile_dashboard")
        app_str = application.application_id
        profile_ids = (
            (Student, application.student_profile_id),
            (Adult, application.primary_guardian_profile_id),
            (Adult, application.secondary_guardian_profile_id),
        )
        log_event(
            event=AuditEvent.RECORD_DELETED,
            resource=application,
            request=request,
            before={
                "application_id": app_str,
                "status": application.status,
                "email": application.email,
            },
            notes=f"Application {app_str} withdrawn (deleted) by its owner.",
        )
        application.delete()
        delete_orphaned_incomplete_profiles(application, profile_ids)
        messages.success(request, f"Your application {app_str} was withdrawn.")
        return redirect("profile_dashboard")


@method_decorator(never_cache, name="dispatch")
class SubmittedView(View):
    template_name = "applications/submitted.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        # Approved student/parent applicants belong on the documents page.
        # Mentors have no Step 10 documents flow.
        if not _is_mentor(application) and application.status in (
            Application.Status.APPROVED,
            Application.Status.APPROVED_SIGNED,
        ):
            return redirect("apply_step10", application_id=application.application_id)
        guard = _require_browser_access(request, application)
        if guard is not None:
            return guard
        if _is_mentor(application):
            current_step, total_steps = _mentor_progress("submitted")
        else:
            current_step = min(max(application.current_step, 10), TOTAL_STEPS)
            total_steps = TOTAL_STEPS
        if application.profile_workflow_version == 1:
            student_draft = ApplicationStudentDraft.objects.filter(
                application=application
            ).first()
            primary_draft = _present_guardian_draft(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
            secondary_draft = _present_guardian_draft(
                application, ApplicationGuardianDraft.Slot.SECONDARY
            )
            student_profile_data = (
                {
                    "legal_first_name": student_draft.legal_first_name,
                    "preferred_first_name": student_draft.preferred_first_name,
                    "last_name": student_draft.last_name,
                }
                if student_draft is not None
                else {}
            )
            primary_guardian_data = (
                {
                    "legal_first_name": primary_draft.legal_first_name,
                    "preferred_first_name": primary_draft.preferred_first_name,
                    "last_name": primary_draft.last_name,
                }
                if primary_draft is not None
                else {}
            )
            secondary_guardian_data = (
                {
                    "legal_first_name": secondary_draft.legal_first_name,
                    "preferred_first_name": secondary_draft.preferred_first_name,
                    "last_name": secondary_draft.last_name,
                }
                if secondary_draft is not None
                else {}
            )
            step8_skipped = secondary_draft is None
            experience_answers = {}
        else:
            student_profile_data = application.data.get("step5-student") or {}
            experience_answers = application.data.get("step6-experience") or {}
            primary_guardian_data = application.data.get("step7-primaryparent") or {}
            secondary_guardian_data = (
                application.data.get("step8-secondaryparent") or {}
            )
            step8_skipped = bool(secondary_guardian_data.get("_skipped"))
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "required_documents_pending": (
                    not application.is_mentor
                    and has_required_application_documents(application)
                    and not required_application_documents_complete(application)
                ),
                "current_step": current_step,
                "total_steps": total_steps,
                "step5_data": student_profile_data,
                "step6_data": experience_answers,
                "step7_data": primary_guardian_data,
                "step8_data": secondary_guardian_data,
                "step8_skipped": step8_skipped,
                "mentor_info_data": application.data.get("mentor_info") or {},
            },
        )
