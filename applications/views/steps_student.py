"""Steps 2-9 of the student/parent application wizard."""

from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from programs.models import AdultStudentRelationship, Program, Student
from programs.utils import (
    calculate_grade,
    format_grade,
    get_academic_year_ending,
)

from ..answers import (
    build_custom_question_snapshot,
    experience_form_version,
    freeze_custom_question_snapshot,
    freeze_structured_question_set,
    structured_experience_form_version,
    structured_fixed_experience_answers,
    structured_question_snapshot,
    switch_custom_question_snapshot,
    validate_custom_question_snapshot,
    validate_structured_application_answers,
)
from ..forms import (
    HOMESCHOOLED,
    NOT_LISTED_SCHOOL,
    ApplicantTypeForm,
    ChooseExistingStudentForm,
    ConfirmSubmitForm,
    OtpVerifyForm,
    ParentHandoffForm,
    ParentInfoForm,
    ProgramSelectForm,
    StudentExperienceForm,
    StudentInfoForm,
)
from ..identity_sync import (
    sync_guardian_identity,
    sync_guardian_relationship_proposal,
    sync_student_identity,
    touch_identity_proposal_baselines,
)
from ..models import (
    Application,
    ApplicationFixedAnswer,
    ApplicationGuardianDraft,
    ApplicationQuestionAnswer,
    ApplicationQuestionSet,
    ApplicationStudentDraft,
    ApplicationStudentDraftRaceEthnicity,
    OtpVerifyResult,
    normalize_step_keys,
)
from ..rate_limiting import check_otp_send_limit, check_otp_verify_limit
from ..services import (
    adult_to_prefill,
    find_unique_adult_by_email,
    find_unique_student_by_email,
    get_program_buckets,
    get_student_emails,
    send_application_documents_required_email,
    send_application_submitted_email,
    send_lead_notification_email,
    student_to_prefill,
    students_for_adult,
)
from .browser import (
    _grant_browser_access,
    _has_browser_access,
    _identity,
    _require_browser_access,
    _start_bootstrap,
    begin_pending_resume,
    complete_pending_resume,
)
from .utils import (
    TOTAL_STEPS,
    _get_application_or_404,
    _is_handoff_authorized,
    _is_mentor,
    _issue_and_send,
    _locked_application_redirect,
    _mentor_progress,
    _redirect_after_email_verified,
    _redirect_to_current_step,
    _require_verified_email,
    _sanitize_payload,
    _save_step_data,
    _student_initial_for,
)


def _locked_application_queryset(using, pk, organization_id):
    return (
        Application.objects.using(using)
        .select_for_update()
        .filter(
            pk=pk,
            organization_id=organization_id,
            superseded_at__isnull=True,
        )
    )


def _step_write_guard(request, current, expected):
    guard = _require_verified_email(request, current)
    if guard is not None:
        return guard
    if current.applicant_type != expected.applicant_type:
        return _redirect_to_current_step(current)
    if not _is_handoff_authorized(request, current):
        return render(
            request,
            "applications/handoff_required.html",
            {"application": current},
        )
    return None


def _student_email_context(application):
    return {
        email.strip().casefold() for email in get_student_emails(application) if email
    }


_GUARDIAN_DRAFT_INITIAL_FIELDS = (
    "legal_first_name",
    "preferred_first_name",
    "last_name",
    "pronouns",
    "relationship_to_student",
    "specific_relationship",
    "email",
    "address",
    "city",
    "state",
    "zip_code",
    "phone_number",
    "phone_type",
    "can_receive_texts",
    "email_updates",
)


def _present_guardian_draft(application, slot, using=None):
    """Return the present typed guardian draft for ``slot``, if any."""
    return (
        ApplicationGuardianDraft.objects.using(using or "default")
        .filter(
            application=application,
            slot=slot,
            presence=ApplicationGuardianDraft.Presence.PRESENT,
        )
        .first()
    )


def _guardian_draft_initial(application, slot):
    draft = _present_guardian_draft(application, slot)
    if draft is None:
        return {}
    return {
        field: value
        for field in _GUARDIAN_DRAFT_INITIAL_FIELDS
        if (value := getattr(draft, field)) not in (None, "")
    }


_STUDENT_DRAFT_DISPLAY_FIELDS = (
    "legal_first_name",
    "preferred_first_name",
    "last_name",
    "pronouns",
    "date_of_birth",
    "address",
    "city",
    "state",
    "zip_code",
    "personal_email",
    "phone_number",
    "phone_type",
    "can_receive_texts",
    "directory_consent",
    "grade",
    "tshirt_size",
    "allergies",
    "dietary_restrictions",
    "medical_notes",
)


def _student_draft_display_fields(draft):
    """Return a typed student draft's answered fields for read-only display."""
    fields = {
        field: value
        for field in _STUDENT_DRAFT_DISPLAY_FIELDS
        if (value := getattr(draft, field)) not in (None, "")
    }
    if draft.is_homeschooled:
        fields["school_name"] = "Homeschooled"
    elif draft.school_not_listed:
        # Keep the flag for confirm-page messaging, but show the entered name.
        fields["school_name"] = draft.school_name or "My school isn't listed"
        fields["school_name_other"] = draft.school_name or ""
        fields["_school_not_listed"] = True
    elif draft.nces_school_id:
        nces = getattr(draft, "nces_school", None)
        fields["school_name"] = str(nces) if nces is not None else draft.nces_school_id
    elif draft.school_name:
        # Legacy name-only draft.
        fields["school_name"] = draft.school_name
    if draft.grade is not None:
        fields["grade"] = str(draft.grade)
    if draft.pk:
        fields["race_ethnicities"] = list(
            ApplicationStudentDraftRaceEthnicity.objects.filter(
                student_draft=draft
            ).values_list("race_ethnicity_id", flat=True)
        )
    return fields


def _student_draft_form_initial(draft):
    """Return StudentInfoForm initial data for a typed student draft."""
    fields = {
        field: value
        for field in _STUDENT_DRAFT_DISPLAY_FIELDS
        if (value := getattr(draft, field)) not in (None, "")
    }
    if draft.is_homeschooled:
        fields["school_name"] = HOMESCHOOLED
    elif draft.school_not_listed:
        fields["school_name"] = NOT_LISTED_SCHOOL
        fields["school_name_other"] = draft.school_name or ""
    elif draft.nces_school_id:
        fields["school_name"] = draft.nces_school_id
    elif draft.school_name:
        # Legacy name-only draft: keep editable as unlisted text.
        fields["school_name"] = NOT_LISTED_SCHOOL
        fields["school_name_other"] = draft.school_name
    if draft.grade is not None:
        fields["grade"] = str(draft.grade)
    if draft.pk:
        fields["race_ethnicities"] = list(
            ApplicationStudentDraftRaceEthnicity.objects.filter(
                student_draft=draft
            ).values_list("race_ethnicity_id", flat=True)
        )
    return fields


def _guardian_draft_email(application, slot):
    draft = _present_guardian_draft(application, slot)
    return (draft.email or "") if draft is not None else ""


def _application_student_for_prefill(application):
    """Return a saved student only when the verified applicant identifies it."""
    wizard_data = application.data or {}
    student_profile_data = (
        wizard_data.get("step5-student") or wizard_data.get("step5") or {}
    )
    student_id = student_profile_data.get("_existing_student_id")
    if isinstance(student_id, bool):
        return None
    if isinstance(student_id, str):
        if not student_id.isdecimal():
            return None
        student_id = int(student_id)
    if not isinstance(student_id, int) or student_id <= 0:
        return None

    student = (
        Student.objects.for_organization(application.organization)
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        return None

    if application.applicant_type == Application.Type.STUDENT:
        if application.status == Application.Status.AWAITING_PARENT:
            handoff_email = (wizard_data.get("step7_handoff") or {}).get("parent_email")
            adult = find_unique_adult_by_email(
                handoff_email, organization=application.organization
            )
            if adult is None:
                return None
        else:
            matched_student = find_unique_student_by_email(
                application.email, organization=application.organization
            )
            return (
                student
                if matched_student and matched_student.pk == student.pk
                else None
            )
    elif application.applicant_type == Application.Type.PARENT:
        adult = find_unique_adult_by_email(
            application.email, organization=application.organization
        )
        if adult is None:
            return None
    else:
        return None

    related = (
        AdultStudentRelationship.objects.for_organization(application.organization)
        .filter(
            organization_id=application.organization_id,
            student_id=student.pk,
            adult_id=adult.pk,
            student__organization_id=application.organization_id,
            adult__organization_id=application.organization_id,
        )
        .exists()
    )
    return student if related else None


def _student_contact_relationship(student, slot, organization_id):
    """Return the contact link only when it belongs to this student and tenant."""
    relationship_id = getattr(student, f"{slot}_contact_relationship_id", None)
    if not relationship_id:
        return None
    return (
        AdultStudentRelationship.objects.for_organization(student.organization)
        .filter(
            pk=relationship_id,
            organization_id=organization_id,
            student_id=student.pk,
            student__organization_id=organization_id,
            adult__organization_id=organization_id,
        )
        .select_related("adult")
        .first()
    )


# ---------------------------------------------------------------------------
# Step 2: applicant type + email
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step2ApplicantTypeView(View):
    template_name = "applications/step2_applicant_type.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        if application.status == Application.Status.AWAITING_PARENT:
            return _redirect_to_current_step(application)
        form = ApplicantTypeForm(
            initial={
                "applicant_type": application.applicant_type or None,
                "email": application.email,
            }
        )
        return self._render(request, application, form)

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        if application.status == Application.Status.AWAITING_PARENT:
            return _redirect_to_current_step(application)
        form = ApplicantTypeForm(request.POST)
        if not form.is_valid():
            return self._render(request, application, form)

        new_email = form.cleaned_data.get("email") or ""
        initial_type = application.applicant_type
        initial_email = (application.email or "").strip().lower()
        using = application._state.db
        response = None
        with transaction.atomic(using=using):
            current = get_object_or_404(
                Application.objects.using(using).select_for_update(),
                pk=application.pk,
                organization_id=application.organization_id,
                superseded_at__isnull=True,
            )
            locked_redirect = _locked_application_redirect(current)
            if locked_redirect is not None:
                response = locked_redirect
            elif (
                current.applicant_type != initial_type
                or (current.email or "").strip().lower() != initial_email
            ):
                response = redirect(
                    "apply_browser_verification", application_id=current.application_id
                )
            else:
                guard = _require_browser_access(request, current, allow_bootstrap=True)
                if guard is not None:
                    response = guard
                elif current.status == Application.Status.AWAITING_PARENT:
                    response = _redirect_to_current_step(current)
                else:
                    old_type = current.applicant_type
                    current.applicant_type = form.cleaned_data["applicant_type"]
                    # Changing the email invalidates a prior verification.
                    email_changed = new_email.lower() != (current.email or "").lower()
                    if email_changed:
                        _start_bootstrap(request, current)
                        current.email_verified_at = None
                        current.otp_hash = ""
                        current.otp_expires_at = None
                        current.otp_attempts = 0
                    current.email = new_email
                    current.current_step = max(current.current_step, 3)
                    current.applicant_progress_at = timezone.now()
                    current.save(
                        update_fields=[
                            "applicant_type",
                            "email",
                            "email_verified_at",
                            "otp_hash",
                            "otp_expires_at",
                            "otp_attempts",
                            "current_step",
                            "applicant_progress_at",
                            "updated_at",
                        ]
                    )
                    application = current

        if response is not None:
            return response

        if old_type != application.applicant_type and application.email_is_verified:
            _grant_browser_access(request, application)

        # If a student didn't provide an email, tell them the parent should
        # take over and stop the wizard here for now.
        if (
            application.applicant_type == Application.Type.STUDENT
            and not application.email
        ):
            messages.info(
                request,
                "Since you don't have your own email yet, please ask a "
                "parent or guardian to fill out this application instead. "
                f"Your application ID is {application.application_id}.",
            )
            return redirect("apply_start")

        # Issue and email the verification code now, at the deterministic
        # transition out of Step 2, so a later page view/reload never has to
        # (and never can) silently generate a new code that invalidates the
        # one the applicant already received.
        if application.email and not application.email_is_verified:
            rate_limited = check_otp_send_limit(request, application.email)
            if rate_limited is not None:
                return rate_limited
            _issue_and_send(application, request)

        # Mentor applicants skip Step 4 (program selection) — they apply
        # to the organization, not to a specific program.
        return redirect("apply_step3", application_id=application.application_id)

    def _render(self, request, application, form):
        if _is_mentor(application):
            current_step, total_steps = _mentor_progress("step2")
        else:
            current_step, total_steps = 2, TOTAL_STEPS
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "current_step": current_step,
                "total_steps": total_steps,
            },
        )


# ---------------------------------------------------------------------------
# Step 3: program selection
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step4ProgramView(View):
    template_name = "applications/step4_program.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard
        future, current, past = get_program_buckets(request.organization)
        form = ProgramSelectForm(
            future_programs=future,
            initial=(
                {"program": application.program_id} if application.program_id else None
            ),
        )
        return self._render(request, application, form, future, current, past)

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard
        future, current, past = get_program_buckets(request.organization)
        form = ProgramSelectForm(request.POST, future_programs=future)
        if not form.is_valid():
            return self._render(request, application, form, future, current, past)

        using = application._state.db
        response = None
        render_args = None
        with transaction.atomic(using=using):
            current_application = get_object_or_404(
                _locked_application_queryset(
                    using, application.pk, application.organization_id
                )
            )
            guard = _require_verified_email(request, current_application)
            if guard is not None:
                response = guard
            elif current_application.status == Application.Status.AWAITING_PARENT:
                response = _redirect_to_current_step(current_application)
            else:
                current_future, current_programs, current_past = get_program_buckets(
                    current_application.organization
                )
                selected_program = form.cleaned_data["program"]
                if current_application.program_id != application.program_id:
                    current_form = ProgramSelectForm(
                        request.POST, future_programs=current_future
                    )
                    current_form.is_valid()
                    current_form.add_error(
                        None,
                        "The selected program changed while this form was being "
                        "saved. Please review your program selection and submit it "
                        "again.",
                    )
                    render_args = (
                        current_application,
                        current_form,
                        current_future,
                        current_programs,
                        current_past,
                    )
                elif selected_program.pk not in {
                    program.pk for program in current_future
                }:
                    current_form = ProgramSelectForm(
                        request.POST, future_programs=current_future
                    )
                    current_form.is_valid()
                    render_args = (
                        current_application,
                        current_form,
                        current_future,
                        current_programs,
                        current_past,
                    )
                else:
                    try:
                        if current_application.program_id != selected_program.pk:
                            switch_custom_question_snapshot(
                                current_application, selected_program
                            )
                    except ValueError:
                        current_form = ProgramSelectForm(
                            request.POST, future_programs=current_future
                        )
                        current_form.is_valid()
                        current_form.add_error(
                            None,
                            "We couldn't safely preserve the saved custom "
                            "application answers. Please contact staff before "
                            "changing programs.",
                        )
                        render_args = (
                            current_application,
                            current_form,
                            current_future,
                            current_programs,
                            current_past,
                        )
                    else:
                        current_application.program_id = selected_program.pk
                        current_application.current_step = max(
                            current_application.current_step, 5
                        )
                        current_application.applicant_progress_at = timezone.now()
                        current_application.save(
                            update_fields=[
                                "data",
                                "program",
                                "current_step",
                                "applicant_progress_at",
                                "updated_at",
                            ]
                        )

        if response is not None:
            return response
        if render_args is not None:
            return self._render(request, *render_args)
        return redirect("apply_continue", application_id=application.application_id)

    def _render(self, request, application, form, future, current, past):
        future_list = list(future)
        program_choices = list(zip(form["program"], future_list))
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "future_programs": future_list,
                "program_choices": program_choices,
                "current_programs": current,
                "past_programs": past,
                "current_step": 4,
                "total_steps": TOTAL_STEPS,
            },
        )


# ---------------------------------------------------------------------------
# Step 4: email verification (OTP)
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step3VerifyEmailView(View):
    template_name = "applications/step3_verify_email.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        if application.email_is_verified:
            # Mentors skip program selection — send them back into the mentor
            # wizard; everyone else continues to Step 4 (program selection).
            return _redirect_after_email_verified(application)
        if not application.email:
            messages.error(
                request,
                "We need an email address before we can verify it. "
                "Please go back and fill in your email.",
            )
            return redirect("apply_step2", application_id=application.application_id)
        # Issue a fresh OTP only when none is pending (e.g., resuming an
        # application that never received one). When a code is already
        # pending, the page just renders so a reload can't invalidate it.
        if not application.otp_hash or not application.otp_expires_at:
            rate_limited = check_otp_send_limit(request, application.email)
            if rate_limited is not None:
                return rate_limited
            if _issue_and_send(application, request):
                messages.info(
                    request,
                    "We just emailed you a fresh verification code. "
                    "Use the code from the newest email.",
                )
        return self._render(request, application, OtpVerifyForm())

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        rate_limited = check_otp_verify_limit(request, application.application_id)
        if rate_limited is not None:
            return rate_limited
        form = OtpVerifyForm(request.POST)
        if not form.is_valid():
            return self._render(request, application, form)
        result = application.verify_otp(form.cleaned_data["code"])
        if result is not OtpVerifyResult.SUCCESS:
            if result is OtpVerifyResult.INVALID:
                message = (
                    "That code didn't match. Double-check it and try again, "
                    "or request a new code below."
                )
            elif result is OtpVerifyResult.EXPIRED:
                message = "That code has expired. Please request a new code below."
            elif result is OtpVerifyResult.TOO_MANY_ATTEMPTS:
                message = (
                    "Too many incorrect attempts. Please request a new code below."
                )
            else:  # OtpVerifyResult.NO_CODE
                message = (
                    "There's no active code for this application. "
                    "Please request a new code below."
                )
            messages.error(request, message)
            return self._render(request, application, form)
        application.current_step = max(application.current_step, 4)
        application.save(update_fields=["current_step", "updated_at"])
        _grant_browser_access(request, application)

        # Check for existing draft applications with the same email.
        # If found, redirect to a page that lets them resume the old one or start over.
        existing_exists = Step3DuplicateFoundView._existing_query(application).exists()

        if existing_exists:
            return redirect(
                "apply_duplicate_found", application_id=application.application_id
            )

        messages.success(request, "Email verified — thanks!")
        return _redirect_after_email_verified(application)

    def _render(self, request, application, form):
        if _is_mentor(application):
            current_step, total_steps = _mentor_progress("step4")
        else:
            current_step, total_steps = 3, TOTAL_STEPS
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "current_step": current_step,
                "total_steps": total_steps,
            },
        )


@method_decorator(never_cache, name="dispatch")
class Step3DuplicateFoundView(View):
    template_name = "applications/step3_duplicate_found.html"

    @staticmethod
    def _existing_query(application):
        return (
            Application.objects.for_organization(application.organization)
            .filter(
                email__iexact=application.email,
                superseded_at__isnull=True,
                status__in=[
                    Application.Status.DRAFT,
                    Application.Status.EMAIL_VERIFIED,
                    Application.Status.AWAITING_PARENT,
                ],
            )
            .exclude(pk=application.pk)
            .filter(
                Q(program__isnull=True)
                | Q(program__organization=application.organization)
            )
            .order_by("-updated_at")
        )

    @staticmethod
    def _requires_guardian_authorization(application):
        return _identity(application)["role"] == "handoff_parent"

    @classmethod
    def _can_supersede(cls, request, application):
        if not cls._requires_guardian_authorization(application):
            return True
        return _has_browser_access(request, application) and _is_handoff_authorized(
            request, application
        )

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard
        existing = self._existing_query(application)
        if not existing.exists():
            return _redirect_after_email_verified(application)

        return render(
            request,
            self.template_name,
            {
                "application": application,
                "count": existing.count(),
                "current_step": 3,
                "total_steps": TOTAL_STEPS,
            },
        )

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard
        guard = _require_browser_access(request, application)
        if guard is not None:
            return guard
        action = request.POST.get("action")
        existing = list(self._existing_query(application))

        if action == "resume":
            target = existing[0] if existing else None
            if target is not None:
                begin_pending_resume(request, application, target)
                response = complete_pending_resume(request, target)
                if response is not None:
                    return response
                messages.info(
                    request,
                    "For your protection, verify access to the existing application "
                    "before it can be resumed. It will remain active until verification succeeds.",
                )
                return redirect(
                    "apply_browser_verification", application_id=target.application_id
                )
            return _redirect_after_email_verified(application)

        elif action == "start_over":
            using = application._state.db
            eligible_statuses = [
                Application.Status.DRAFT,
                Application.Status.EMAIL_VERIFIED,
                Application.Status.AWAITING_PARENT,
            ]
            locked_applications = []
            skipped_handoff = False
            stale_current = False
            with transaction.atomic(using=using):
                locked_applications = list(
                    Application.objects.using(using)
                    .for_organization(application.organization)
                    .filter(
                        Q(pk=application.pk)
                        | Q(
                            email__iexact=application.email,
                            superseded_at__isnull=True,
                            status__in=eligible_statuses,
                        )
                    )
                    .order_by("pk")
                    .select_for_update()
                )
                current = next(
                    (item for item in locked_applications if item.pk == application.pk),
                    None,
                )
                if (
                    current is None
                    or current.superseded_at is not None
                    or current.email != application.email
                    or current.email_verified_at is None
                    or current.status not in eligible_statuses
                    or not _has_browser_access(request, current)
                ):
                    stale_current = True
                else:
                    candidates = [
                        item
                        for item in locked_applications
                        if item.pk != current.pk
                        and item.superseded_at is None
                        and item.status in eligible_statuses
                        and (item.email or "").strip().casefold()
                        == (current.email or "").strip().casefold()
                    ]
                    program_ids = {
                        item.program_id
                        for item in candidates
                        if item.program_id is not None
                    }
                    valid_program_ids = set(
                        Program.objects.using(using)
                        .for_organization(current.organization)
                        .filter(pk__in=program_ids)
                        .values_list("pk", flat=True)
                    )
                    now = timezone.now()
                    for candidate in candidates:
                        if (
                            candidate.program_id is not None
                            and candidate.program_id not in valid_program_ids
                        ):
                            skipped_handoff = True
                            continue
                        if not self._can_supersede(request, candidate):
                            skipped_handoff = True
                            continue
                        candidate.superseded_at = now
                        candidate.save(update_fields=["superseded_at"])

            if stale_current:
                messages.error(
                    request,
                    "This application changed before the restart could be completed. "
                    "No earlier applications were changed. Please start again.",
                )
                return redirect("apply_start")
            if skipped_handoff:
                messages.warning(
                    request,
                    "Some earlier applications remain active because additional "
                    "verification is required. No application details were changed.",
                )
            else:
                messages.info(
                    request,
                    "Eligible earlier applications were kept as superseded records "
                    "with their uploaded documents. Starting fresh.",
                )
            return _redirect_after_email_verified(application)

        return self.get(request, application_id)


@method_decorator(never_cache, name="dispatch")
class Step3ResendCodeView(View):
    def post(self, request, application_id: str):
        from .. import services as _services

        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_browser_access(request, application, allow_bootstrap=True)
        if guard is not None:
            return guard
        if not application.email:
            return redirect("apply_step2", application_id=application.application_id)
        rate_limited = check_otp_send_limit(request, application.email)
        if rate_limited is not None:
            return rate_limited
        try:
            code = application.issue_otp()
            _services.send_otp_email(application, code, request=request)
            messages.success(
                request, "A new verification code has been emailed to you."
            )
        except Exception:
            from .utils import logger

            logger.exception(
                "Failed to resend OTP for application %s", application.application_id
            )
            messages.error(
                request,
                "Sorry, we couldn't send a new code right now. Please try again in a minute.",
            )
        return redirect("apply_step3", application_id=application.application_id)


# ---------------------------------------------------------------------------
# Step 5: student information (with optional existing-student picker for
# parents who have multiple children on file).
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step5StudentInfoView(View):
    template_name = "applications/step5_student_info.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        program_start_date = (
            application.program.start_date if application.program else None
        )
        chosen_student, picker = self._existing_student_picker(application, request.GET)
        initial = self._initial(application, chosen_student)
        form = StudentInfoForm(
            initial=initial,
            program_start_date=program_start_date,
            derive_graduation_year=True,
            tshirt_enabled=(
                application.program.has_feature("tshirt-size")
                if application.program
                else False
            ),
        )
        return self._render(
            request,
            application,
            form,
            picker,
            chosen_student,
            program_start_date=program_start_date,
        )

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        chosen_student, picker = self._existing_student_picker(
            application, request.POST
        )
        program_start_date = (
            application.program.start_date if application.program else None
        )
        # If the parent picked an existing student via the picker but
        # didn't yet submit the main form, just re-render with prefill.
        if picker is not None and "_pick_student" in request.POST:
            form = StudentInfoForm(
                initial=self._initial(application, chosen_student),
                program_start_date=program_start_date,
                derive_graduation_year=True,
                tshirt_enabled=(
                    application.program.has_feature("tshirt-size")
                    if application.program
                    else False
                ),
            )
            return self._render(
                request,
                application,
                form,
                picker,
                chosen_student,
                program_start_date=program_start_date,
            )

        form = StudentInfoForm(
            request.POST,
            program_start_date=program_start_date,
            derive_graduation_year=True,
            tshirt_enabled=(
                application.program.has_feature("tshirt-size")
                if application.program
                else False
            ),
        )
        if not form.is_valid():
            return self._render(
                request,
                application,
                form,
                picker,
                chosen_student,
                program_start_date=program_start_date,
            )

        # Add warnings for age
        dob = form.cleaned_data["date_of_birth"]
        today = timezone.localdate()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

        warnings = []
        if age < 5:
            warnings.append(
                "The birthdate seems a bit young for our programs, please double-check the birthdate to continue."
            )
        elif age == 18:
            warnings.append(
                "The birthdate seems a bit old for our programs,  please double-check the birthdate to continue."
            )

        # Add warnings for grade range
        if application.program:
            grade_str = form.cleaned_data.get("grade")
            if grade_str:
                grade = int(grade_str)
                p = application.program
                if p.grade_range_start is not None and p.grade_range_end is not None:
                    if grade < p.grade_range_start or grade > p.grade_range_end:
                        warnings.append(
                            f"The grade you entered ({format_grade(grade)}) seems to be outside the recommended grade range for this program ({p.grade_range_display}). Please double-check the grade to continue."
                        )

        if warnings:
            # If we have warnings, the user MUST confirm the relevant fields.
            if any("birthdate" in warning or "age" in warning for warning in warnings):
                form.fields["confirm_age"].required = True
            if any("grade" in warning for warning in warnings):
                form.fields["confirm_grade"].required = True

            form._errors = None  # Force re-validation
            if not form.is_valid():
                return self._render(
                    request,
                    application,
                    form,
                    picker,
                    chosen_student,
                    warnings=warnings,
                    program_start_date=program_start_date,
                )

        if application.profile_workflow_version == 1:
            return self._post_structured(
                request, application, form, picker, chosen_student, program_start_date
            )

        payload = _sanitize_payload(form.cleaned_data)
        # Turn the "My school isn't listed" option into a flag so we don't
        # persist the sentinel value as a school name.
        if payload.get("school_name") == NOT_LISTED_SCHOOL:
            payload["_school_not_listed"] = True
            payload["school_name"] = ""
        if chosen_student is not None:
            payload["_existing_student_id"] = chosen_student.pk
        matched_student = None
        if (
            chosen_student is None
            and application.applicant_type == Application.Type.STUDENT
        ):
            # Returning student: remember which Student record matched so
            # Step 6 can prefill the primary parent/guardian automatically.
            matched_student = find_unique_student_by_email(
                application.email, organization=application.organization
            )
            if matched_student is not None:
                payload["_existing_student_id"] = matched_student.pk

        def validate_current(current):
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id or (
                current.program_id and current.program.start_date != program_start_date
            ):
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the student information and submit it again.",
                )
                return self._render(
                    request,
                    current,
                    form,
                    picker,
                    chosen_student,
                    program_start_date=(
                        current.program.start_date if current.program else None
                    ),
                )
            current_chosen_student, current_picker = self._existing_student_picker(
                current, request.POST
            )
            if getattr(current_chosen_student, "pk", None) != getattr(
                chosen_student, "pk", None
            ):
                form.add_error(
                    None,
                    "The selected student record changed while this form was being "
                    "saved. Please review the selection and submit it again.",
                )
                return self._render(
                    request,
                    current,
                    form,
                    current_picker,
                    current_chosen_student,
                    program_start_date=(
                        current.program.start_date if current.program else None
                    ),
                )
            if current.applicant_type == Application.Type.STUDENT:
                current_matched_student = find_unique_student_by_email(
                    current.email, organization=current.organization
                )
                if getattr(current_matched_student, "pk", None) != getattr(
                    matched_student, "pk", None
                ):
                    form.add_error(
                        None,
                        "The existing student match changed while this form was "
                        "being saved. Please review the information and submit it "
                        "again.",
                    )
                    return self._render(
                        request,
                        current,
                        form,
                        current_picker,
                        current_chosen_student,
                        program_start_date=(
                            current.program.start_date if current.program else None
                        ),
                    )
            return None

        response = _save_step_data(
            application,
            "step5-student",
            payload,
            next_step=6,
            validate_current=validate_current,
        )
        if response is not None:
            return response

        return redirect("apply_step6", application_id=application.application_id)

    def _post_structured(
        self, request, application, form, picker, chosen_student, program_start_date
    ):
        using = application._state.db
        cleaned = form.cleaned_data
        with transaction.atomic(using=using):
            current = _locked_application_queryset(
                using, application.pk, application.organization_id
            ).first()
            if current is None:
                return redirect("apply_start")
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id or (
                current.program_id and current.program.start_date != program_start_date
            ):
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the student information and submit it again.",
                )
                return self._render(
                    request,
                    current,
                    form,
                    picker,
                    chosen_student,
                    program_start_date=(
                        current.program.start_date if current.program else None
                    ),
                )
            current_chosen_student, current_picker = self._existing_student_picker(
                current, request.POST
            )
            if getattr(current_chosen_student, "pk", None) != getattr(
                chosen_student, "pk", None
            ):
                form.add_error(
                    None,
                    "The selected student record changed while this form was being "
                    "saved. Please review the selection and submit it again.",
                )
                return self._render(
                    request,
                    current,
                    form,
                    current_picker,
                    current_chosen_student,
                    program_start_date=(
                        current.program.start_date if current.program else None
                    ),
                )

            school_not_listed = bool(cleaned.get("school_not_listed"))
            nces_school_id = cleaned.get("school_catalog_id")
            school_name_other = (cleaned.get("school_name_other") or "").strip()
            # Persist a display name for review/legacy compatibility. For an
            # NCES selection this is the catalog label; for unlisted it is the
            # applicant-entered text; for unanswered/cleared it is empty.
            school_display_name = ""
            if school_not_listed:
                school_display_name = school_name_other
            elif nces_school_id:
                school_display_name = (cleaned.get("school_nces_name") or "").strip()
            grade = cleaned.get("grade")
            graduation_year = cleaned["graduation_year"]
            draft, _created = ApplicationStudentDraft.objects.using(
                using
            ).update_or_create(
                application=current,
                defaults=dict(
                    organization=current.organization,
                    legal_first_name=cleaned.get("legal_first_name") or "",
                    preferred_first_name=cleaned.get("preferred_first_name") or "",
                    last_name=cleaned.get("last_name") or "",
                    pronouns=cleaned.get("pronouns") or "",
                    date_of_birth=cleaned.get("date_of_birth"),
                    confirm_age=bool(cleaned.get("confirm_age")),
                    address=cleaned.get("address") or "",
                    city=cleaned.get("city") or "",
                    state=cleaned.get("state") or "",
                    zip_code=cleaned.get("zip_code") or "",
                    personal_email=cleaned.get("personal_email") or "",
                    phone_number=cleaned.get("phone_number") or "",
                    phone_type=cleaned.get("phone_type") or "",
                    can_receive_texts=bool(cleaned.get("can_receive_texts")),
                    directory_consent=bool(cleaned.get("directory_consent")),
                    nces_school_id=nces_school_id,
                    school_name=school_display_name,
                    school_not_listed=school_not_listed,
                    is_homeschooled=bool(cleaned.get("is_homeschooled")),
                    grade=int(grade) if grade else None,
                    confirm_grade=bool(cleaned.get("confirm_grade")),
                    graduation_year=graduation_year,
                    tshirt_size=cleaned.get("tshirt_size") or "",
                    allergies=cleaned.get("allergies") or "",
                    allergies_answered=True,
                    dietary_restrictions=cleaned.get("dietary_restrictions") or "",
                    dietary_restrictions_answered=True,
                    medical_notes=cleaned.get("medical_notes") or "",
                    medical_notes_answered=True,
                ),
            )
            race_ethnicities = cleaned.get("race_ethnicities")
            if race_ethnicities is not None:
                selected_ids = set(race_ethnicities.values_list("pk", flat=True))
                links = ApplicationStudentDraftRaceEthnicity.objects.using(
                    using
                ).filter(student_draft=draft)
                existing_ids = set(links.values_list("race_ethnicity_id", flat=True))
                links.filter(race_ethnicity_id__in=existing_ids - selected_ids).delete()
                for race_id in selected_ids - existing_ids:
                    ApplicationStudentDraftRaceEthnicity.objects.using(using).create(
                        organization=current.organization,
                        student_draft=draft,
                        race_ethnicity_id=race_id,
                    )

            sync_student_identity(
                current,
                draft,
                request=request,
                existing_student=chosen_student,
                using=using,
            )

            current.current_step = max(current.current_step, 6)
            current.applicant_progress_at = timezone.now()
            current.save(
                using=using,
                update_fields=["current_step", "applicant_progress_at", "updated_at"],
            )
            touch_identity_proposal_baselines(current, using=using)
        return redirect("apply_step6", application_id=application.application_id)

    def _existing_student_picker(self, application, post=None):
        """Return (chosen_student, picker_form_or_None)."""
        if application.applicant_type != Application.Type.PARENT:
            return None, None
        adult = find_unique_adult_by_email(
            application.email, organization=application.organization
        )
        students = students_for_adult(adult, organization=application.organization)
        if not students:
            return None, None
        qs = Student.objects.for_organization(application.organization).filter(
            pk__in=[s.pk for s in students]
        )
        picker = ChooseExistingStudentForm(post or None, students=qs)
        chosen = None
        # Honor previously-saved choice in application.data
        prior_id = (
            (application.data or {})
            .get("step5-student", {})
            .get("_existing_student_id")
        )
        if post is not None and picker.is_valid():
            chosen = picker.cleaned_data.get("student")
        elif prior_id:
            chosen = qs.filter(pk=prior_id).first()
        return chosen, picker

    def _initial(self, application, chosen_student):
        if chosen_student is not None:
            initial = student_to_prefill(chosen_student)
            initial["personal_email"] = (
                chosen_student.personal_email or application.email or ""
            )
            # Add grade prefill based on program start date
            if chosen_student.graduation_year:
                ref_date = (
                    application.program.start_date
                    if application and application.program
                    else None
                )
                grade = calculate_grade(chosen_student.graduation_year, ref_date)
                if grade is not None:
                    initial["grade"] = grade
            return initial
        if application.profile_workflow_version == 1:
            draft = ApplicationStudentDraft.objects.filter(
                application=application
            ).first()
            if draft is not None:
                return _student_draft_form_initial(draft)
            if application.applicant_type == Application.Type.STUDENT:
                return {"personal_email": application.email}
            return {}
        return _student_initial_for(application)

    def _render(
        self,
        request,
        application,
        form,
        picker,
        chosen_student,
        warnings=None,
        program_start_date=None,
    ):
        from ..services import latest_program_for_student

        academic_year_ending = get_academic_year_ending(program_start_date)

        # Determine which Student record (if any) we're prefilling from so
        # we can show a friendly "Welcome back" banner.
        prefill_student = chosen_student
        if (
            prefill_student is None
            and application.applicant_type == Application.Type.STUDENT
            and not (application.data or {}).get("step5-student")
        ):
            prefill_student = find_unique_student_by_email(
                application.email, organization=application.organization
            )
        welcome_back = None
        if prefill_student is not None:
            display_name = (
                prefill_student.preferred_first_name
                or prefill_student.legal_first_name
                or str(prefill_student)
            )
            welcome_back = {
                "name": display_name,
                "last_program": latest_program_for_student(prefill_student),
            }

        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "picker": picker,
                "chosen_student": chosen_student,
                "warnings": warnings,
                "welcome_back": welcome_back,
                "academic_year_ending": academic_year_ending,
                "program_start_date": program_start_date,
                "current_step": 5,
                "total_steps": TOTAL_STEPS,
            },
        )


@method_decorator(never_cache, name="dispatch")
class Step6ExperienceView(View):
    template_name = "applications/step6_experience.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        snapshot, version, error = self._prepare_question_state(application)
        if application.profile_workflow_version == 1:
            try:
                initial = structured_fixed_experience_answers(application)
            except ValueError as exc:
                initial = {}
                error = str(exc)
        else:
            initial = (
                normalize_step_keys(application.data).get("step6-experience") or {}
            )
        initial["experience_version"] = version
        form = StudentExperienceForm(
            initial=initial,
            applicant_type=application.applicant_type,
            snapshot=snapshot,
        )
        if error:
            form.is_valid()
            form.add_error(None, error)
        return self._render(request, application, form)

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        locked_redirect = _locked_application_redirect(application)
        if locked_redirect is not None:
            return locked_redirect
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        snapshot, version, state_error = self._prepare_question_state(
            application, freeze_structured=False
        )
        form = StudentExperienceForm(
            request.POST,
            applicant_type=application.applicant_type,
            snapshot=snapshot,
        )
        if state_error:
            form.is_valid()
            form.add_error(None, state_error)
            return self._render(request, application, form)
        if not form.is_valid():
            return self._render(request, application, form)
        if application.profile_workflow_version == 1:
            return self._post_structured(
                request,
                application,
                form,
                version,
                form.answered_snapshot(),
            )
        current_data = application.data or {}
        needs_version = bool(snapshot) or bool(current_data.get("step6-experience"))
        posted_version = request.POST.get("experience_version", "")
        if (needs_version or posted_version) and not constant_time_compare(
            posted_version, version
        ):
            form.add_error(
                None,
                "Your application answers changed after you opened this page. "
                "Your entries are still shown but were not saved. Reload the page "
                "before trying again.",
            )
            return self._render(request, application, form)
        cleaned_data = {
            key: value
            for key, value in form.cleaned_data.items()
            if key != "experience_version" and not key.startswith("question_")
        }
        payload = _sanitize_payload(cleaned_data)
        answered_snapshot = form.answered_snapshot()

        def validate_current(current):
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review your answers and submit them again.",
                )
                return self._render(request, current, form)
            try:
                current_version = experience_form_version(current)
            except ValueError as exc:
                form.add_error(None, str(exc))
                return self._render(request, current, form)
            if not constant_time_compare(current_version, version):
                form.add_error(
                    None,
                    "Your application answers changed while this form was being "
                    "saved. Your entries are still shown but were not saved. "
                    "Reload the page before trying again.",
                )
                return self._render(request, current, form)
            return None

        response = _save_step_data(
            application,
            "step6-experience",
            payload,
            next_step=7,
            validate_current=validate_current,
            wizard_data_updates=(
                {
                    "step6-custom": answered_snapshot,
                    "_custom_question_program_id": application.program_id,
                }
                if application.program_id
                else None
            ),
        )
        if response is not None:
            return response
        return redirect("apply_step7", application_id=application.application_id)

    @staticmethod
    def _prepare_question_state(application, freeze_structured=True):
        snapshot = []
        try:
            if application.profile_workflow_version == 1:
                if freeze_structured:
                    snapshot = freeze_structured_question_set(application)
                    application.refresh_from_db()
                else:
                    snapshot = structured_question_snapshot(application)
                    if snapshot is None:
                        raise ValueError(
                            "The program changed or its question set is not loaded. "
                            "Reload this page before continuing."
                        )
                version = structured_experience_form_version(application)
                return snapshot, version, None
            if application.program_id:
                snapshot = freeze_custom_question_snapshot(application)
                application.refresh_from_db()
            version = experience_form_version(application)
            return snapshot, version, None
        except ValueError as exc:
            return [], "", str(exc)

    def _post_structured(self, request, application, form, version, answered_snapshot):
        using = application._state.db
        posted_version = request.POST.get("experience_version", "")
        fixed_answers = {
            key: value
            for key, value in form.cleaned_data.items()
            if key
            in (
                "interest_reason",
                "hoped_gains",
                "prior_robotics_experience",
                "referral_source",
            )
        }
        with transaction.atomic(using=using):
            current = _locked_application_queryset(
                using, application.pk, application.organization_id
            ).first()
            if current is None:
                return redirect("apply_start")
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if (
                current.profile_workflow_version != application.profile_workflow_version
                or current.profile_workflow_version != 1
            ):
                form.add_error(
                    None,
                    "The application workflow changed while this form was open. "
                    "Reload the page before continuing.",
                )
                return self._render(request, current, form)
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review your answers and submit them again.",
                )
                return self._render(request, current, form)
            try:
                current_version = structured_experience_form_version(
                    current, using=using, lock=True
                )
            except ValueError as exc:
                form.add_error(None, str(exc))
                return self._render(request, current, form)
            if not constant_time_compare(
                posted_version, version
            ) or not constant_time_compare(current_version, version):
                form.add_error(
                    None,
                    "Your application answers changed after you opened this page. "
                    "Your entries are still shown but were not saved. Reload the page "
                    "before trying again.",
                )
                return self._render(request, current, form)
            try:
                current_snapshot = structured_question_snapshot(current, using=using)
                if current_snapshot is None:
                    raise ValueError("Program-specific questions have not been frozen.")
                if set(fixed_answers) != {
                    "interest_reason",
                    "hoped_gains",
                    "prior_robotics_experience",
                    "referral_source",
                } or any(
                    not isinstance(value, str) for value in fixed_answers.values()
                ):
                    raise ValueError("Fixed application answers are malformed.")
                submitted = {item["question_id"]: item for item in answered_snapshot}
                if len(submitted) != len(current_snapshot) or any(
                    item["question_id"] not in submitted
                    or submitted[item["question_id"]].get("question_text")
                    != item["question_text"]
                    or submitted[item["question_id"]].get("required")
                    is not item["required"]
                    or not isinstance(submitted[item["question_id"]].get("answer"), str)
                    for item in current_snapshot
                ):
                    raise ValueError("The frozen application question set changed.")
                question_set = ApplicationQuestionSet._base_manager.using(using).get(
                    application_id=current.pk,
                    organization_id=current.organization_id,
                    program_id=current.program_id,
                )
                question_answers = list(
                    ApplicationQuestionAnswer._base_manager.using(using)
                    .filter(question_set_id=question_set.pk)
                    .order_by("position", "pk")
                    .select_for_update()
                )
                if len(question_answers) != len(current_snapshot):
                    raise ValueError("The frozen application question set changed.")
                submitted_by_id = {
                    str(item["question_id"]): item for item in answered_snapshot
                }
                for row, frozen_item in zip(question_answers, current_snapshot):
                    posted = submitted_by_id.get(str(row.question_id))
                    if (
                        posted is None
                        or row.organization_id != current.organization_id
                        or row.question_text != frozen_item["question_text"]
                        or row.is_required != frozen_item["required"]
                    ):
                        raise ValueError("The frozen application question set changed.")
                for key, answer in fixed_answers.items():
                    ApplicationFixedAnswer.objects.using(using).update_or_create(
                        organization_id=current.organization_id,
                        application_id=current.pk,
                        source_step="step6-experience",
                        question_key=key,
                        defaults={"answer": answer},
                    )
                for row in question_answers:
                    row.answer = submitted_by_id[str(row.question_id)]["answer"]
                    row.save(using=using, update_fields=["answer"])
            except ValueError as exc:
                form.add_error(None, str(exc))
                return self._render(request, current, form)
            current.current_step = max(current.current_step, 7)
            current.applicant_progress_at = timezone.now()
            current.save(
                update_fields=["current_step", "applicant_progress_at", "updated_at"]
            )
        return redirect("apply_step7", application_id=application.application_id)

    def _render(self, request, application, form):
        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "current_step": 6,
                "total_steps": TOTAL_STEPS,
            },
        )


# ---------------------------------------------------------------------------
# Step 6: primary parent / guardian (with optional handoff if a student
# started the application).
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step7PrimaryParentView(View):
    template_name = "applications/step7_primary_parent.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        form, handoff_form, mode, existing_adult = self._build_forms(application)
        return self._render(
            request, application, form, handoff_form, mode, existing_adult
        )

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        form, handoff_form, mode, existing_adult = self._build_forms(
            application, request.POST
        )

        if mode == "handoff":
            if not handoff_form.is_valid():
                return self._render(
                    request, application, form, handoff_form, mode, existing_adult
                )
            using = application._state.db
            response = None
            render_args = None
            handoff_saved = False
            with transaction.atomic(using=using):
                current = get_object_or_404(
                    _locked_application_queryset(
                        using, application.pk, application.organization_id
                    )
                )
                guard = _require_verified_email(request, current)
                if guard is not None:
                    response = guard
                elif not _is_handoff_authorized(request, current):
                    render_args = (current, None, None, None, None)
                else:
                    current.normalize_step_data(save=False)
                    (
                        current_form,
                        current_handoff_form,
                        current_mode,
                        current_adult,
                    ) = self._build_forms(current, request.POST)
                    if current_mode != "handoff" or not current_handoff_form.is_valid():
                        render_args = (
                            current,
                            current_form,
                            current_handoff_form,
                            current_mode,
                            current_adult,
                        )
                    else:
                        parent_email = current_handoff_form.cleaned_data["parent_email"]
                        data = dict(current.data or {})
                        data["step7_handoff"] = {"parent_email": parent_email}
                        current.data = data
                        current.status = Application.Status.AWAITING_PARENT
                        current.current_step = max(current.current_step, 7)
                        current.issue_handoff_token()
                        current.applicant_progress_at = timezone.now()
                        current.save(
                            update_fields=[
                                "data",
                                "status",
                                "current_step",
                                "applicant_progress_at",
                                "updated_at",
                            ]
                        )
                        application.data = current.data
                        application.status = current.status
                        application.current_step = current.current_step
                        application.handoff_token = current.handoff_token
                        handoff_saved = True

            if response is not None:
                return response
            if render_args is not None:
                (
                    current,
                    current_form,
                    current_handoff_form,
                    current_mode,
                    current_adult,
                ) = render_args
                if current_mode is None:
                    return render(
                        request,
                        "applications/handoff_required.html",
                        {"application": current},
                    )
                return self._render(
                    request,
                    current,
                    current_form,
                    current_handoff_form,
                    current_mode,
                    current_adult,
                )
            if not handoff_saved:
                return _redirect_to_current_step(application)

            from ..services import send_parent_handoff_email

            send_parent_handoff_email(application, parent_email, request=request)
            messages.success(
                request,
                "We emailed the parent/guardian a link to continue this "
                "application. You can close this window — they'll take "
                f"over from here. Application ID: {application.application_id}.",
            )
            return redirect("apply_start")

        # Normal form submission for primary parent info.
        if not form.is_valid():
            return self._render(
                request, application, form, handoff_form, mode, existing_adult
            )

        if application.profile_workflow_version == 1:
            return self._post_structured(
                request, application, form, handoff_form, mode, existing_adult
            )

        payload = _sanitize_payload(form.cleaned_data)

        student_email_context = _student_email_context(application)

        def validate_current(current):
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the contact information and submit it again.",
                )
            elif _student_email_context(current) != student_email_context:
                form.add_error(
                    None,
                    "The student contact information changed while this form was "
                    "being saved. Please review the contact information and submit "
                    "it again.",
                )
            elif form.email_matches_other_parent(
                ((current.data or {}).get("step8-secondaryparent") or {}).get("email")
            ):
                form.add_error("email", ParentInfoForm.DUPLICATE_PARENT_EMAIL_ERROR)
            else:
                return None
            return self._render(
                request, current, form, handoff_form, mode, existing_adult
            )

        response = _save_step_data(
            application,
            "step7-primaryparent",
            payload,
            next_step=8,
            validate_current=validate_current,
        )
        if response is not None:
            return response
        return redirect("apply_step8", application_id=application.application_id)

    def _post_structured(
        self, request, application, form, handoff_form, mode, existing_adult
    ):
        using = application._state.db
        cleaned = form.cleaned_data
        with transaction.atomic(using=using):
            current = get_object_or_404(
                _locked_application_queryset(
                    using, application.pk, application.organization_id
                )
            )
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the contact information and submit it again.",
                )
                return self._render(
                    request, current, form, handoff_form, mode, existing_adult
                )
            student_draft = (
                ApplicationStudentDraft.objects.using(using)
                .filter(application=current)
                .first()
            )
            guardian_draft, _created = ApplicationGuardianDraft.objects.using(
                using
            ).update_or_create(
                application=current,
                slot=ApplicationGuardianDraft.Slot.PRIMARY,
                defaults=dict(
                    organization=current.organization,
                    presence=ApplicationGuardianDraft.Presence.PRESENT,
                    legal_first_name=cleaned.get("legal_first_name") or "",
                    preferred_first_name=cleaned.get("preferred_first_name") or "",
                    last_name=cleaned.get("last_name") or "",
                    pronouns=cleaned.get("pronouns") or "",
                    relationship_to_student=cleaned.get("relationship_to_student")
                    or "",
                    specific_relationship=cleaned.get("specific_relationship") or "",
                    email=cleaned.get("email") or "",
                    address=cleaned.get("address") or "",
                    city=cleaned.get("city") or "",
                    state=cleaned.get("state") or "",
                    zip_code=cleaned.get("zip_code") or "",
                    phone_number=cleaned.get("phone_number") or "",
                    phone_type=cleaned.get("phone_type") or "",
                    can_receive_texts=bool(cleaned.get("can_receive_texts")),
                    email_updates=bool(cleaned.get("email_updates")),
                ),
            )
            sync_guardian_identity(
                current, guardian_draft, request=request, using=using
            )
            if student_draft is not None:
                sync_guardian_relationship_proposal(
                    current,
                    student_draft=student_draft,
                    guardian_draft=guardian_draft,
                    using=using,
                )
            current.current_step = max(current.current_step, 8)
            current.applicant_progress_at = timezone.now()
            current.save(
                using=using,
                update_fields=["current_step", "applicant_progress_at", "updated_at"],
            )
            touch_identity_proposal_baselines(current, using=using)
        return redirect("apply_step8", application_id=application.application_id)

    def _build_forms(self, application, post=None):
        """Decide which form mode to show:
        - "handoff": student initiated and no parent email is on file yet,
          ask for a parent email to take over.
        - "form": show the actual ParentInfoForm.
        Returns (form, handoff_form, mode).
        """
        if application.profile_workflow_version == 1:
            saved = _guardian_draft_initial(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
        else:
            saved = (application.data or {}).get("step7-primaryparent") or {}
        # If the student initiated and we don't have a parent yet, default to
        # asking for a handoff email — unless they're already filling out the
        # form (post with parent fields), or they previously entered parent
        # info.
        student_initiated = application.applicant_type == Application.Type.STUDENT
        already_handed_off = bool((application.data or {}).get("step7_handoff"))
        # If a handoff already happened, the parent has now arrived via the
        # email link. Look the adult up by the parent_email captured at
        # handoff time (rather than the student's email) and show them the
        # parent form directly — never loop back into handoff mode.
        handoff_email = (
            (application.data or {}).get("step7_handoff", {}).get("parent_email")
        )
        existing_adult = None
        student = _application_student_for_prefill(application)
        if not saved and student is not None:
            relationship = _student_contact_relationship(
                student, "primary", application.organization_id
            )
            if relationship is not None:
                existing_adult = relationship.adult
        if not saved and existing_adult is None:
            lookup_email = application.email
            if student_initiated:
                lookup_email = (
                    handoff_email
                    if application.status == Application.Status.AWAITING_PARENT
                    else None
                )
            if lookup_email:
                existing_adult = find_unique_adult_by_email(
                    lookup_email, organization=application.organization
                )

        student_emails = get_student_emails(application)
        if application.profile_workflow_version == 1:
            other_parent_email = _guardian_draft_email(
                application, ApplicationGuardianDraft.Slot.SECONDARY
            )
        else:
            other_parent_email = (
                (application.data or {}).get("step8-secondaryparent") or {}
            ).get("email")
        if student_initiated and not saved and not already_handed_off:
            # Student is applying — the parent still needs to take over.
            # If we already know the parent's email (returning student's
            # primary_contact, or a found Adult), prefill the handoff form
            # so the student doesn't have to look it up; they just confirm.
            mode = "handoff"
            handoff_initial = {}
            if existing_adult and existing_adult.personal_email:
                handoff_initial["parent_email"] = existing_adult.personal_email
            if post:
                handoff_form = ParentHandoffForm(
                    post,
                    student_emails=student_emails,
                    other_parent_email=other_parent_email,
                )
            else:
                handoff_form = ParentHandoffForm(
                    initial=handoff_initial,
                    student_emails=student_emails,
                    other_parent_email=other_parent_email,
                )
            return (
                ParentInfoForm(
                    initial=saved or {},
                    student_emails=student_emails,
                    other_parent_email=other_parent_email,
                ),
                handoff_form,
                mode,
                existing_adult,
            )

        # Prefer prior saved data, then existing adult lookup. If we came in
        # via a handoff and have no other info, at least seed the parent's
        # email field.
        initial = saved or (
            adult_to_prefill(existing_adult, student=student) if existing_adult else {}
        )
        if not initial:
            if handoff_email:
                initial = {"email": handoff_email}
            elif application.applicant_type == Application.Type.PARENT:
                initial = {
                    "email": application.email
                }  # application email field, not Adult.email
        # For new applications (no saved data), default primary to opted-in.
        if not saved and "email_updates" not in initial:
            initial["email_updates"] = True
        form = ParentInfoForm(
            post or None,
            initial=initial,
            student_emails=student_emails,
            other_parent_email=other_parent_email,
        )
        # form.fields["first_name"].help_text = (
        #     "Please provide the primary adult contact's information. "
        #     "The primary adult contact is the one we will reach out to "
        #     "first in an emergency."
        # )
        return (
            form,
            ParentHandoffForm(
                student_emails=student_emails,
                other_parent_email=other_parent_email,
            ),
            "form",
            existing_adult,
        )

    def _render(
        self, request, application, form, handoff_form, mode, existing_adult=None
    ):
        from ..services import latest_program_for_adult

        welcome_back = None
        # Only show "welcome back" if we actually prefilled from an existing
        # adult record (i.e., we're in form mode and the form is unbound, or
        # bound but came in with prefilled initial data). Don't show it if
        # the applicant has already saved step7 data in a previous visit.
        if application.profile_workflow_version == 1:
            saved = _guardian_draft_initial(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
        else:
            saved = (application.data or {}).get("step7-primaryparent") or {}
        if existing_adult is not None and not saved and mode == "form":
            display_name = (
                existing_adult.preferred_first_name
                or existing_adult.legal_first_name
                or str(existing_adult)
            )
            welcome_back = {
                "name": display_name,
                "last_program": latest_program_for_adult(existing_adult),
            }
        # Show the swap box if step8 is already saved, OR if the returning
        # student has a secondary_contact on file (step8 prefill exists but
        # hasn't been submitted yet).  Also collect the secondary's display
        # name so the template can show it in the swap prompt.
        has_secondary = False
        secondary_name = None
        secondary_guardian_data = (application.data or {}).get(
            "step8-secondaryparent"
        ) or {}
        if secondary_guardian_data:
            has_secondary = True
            first = secondary_guardian_data.get("legal_first_name") or ""
            last = secondary_guardian_data.get("last_name") or ""
            secondary_name = " ".join(filter(None, [first, last])) or None
        if not has_secondary:
            student = _application_student_for_prefill(application)
            relationship = (
                _student_contact_relationship(
                    student, "secondary", application.organization_id
                )
                if student is not None
                else None
            )
            if relationship is not None:
                has_secondary = True
                sc = relationship.adult
                secondary_name = (
                    " ".join(
                        filter(
                            None,
                            [
                                sc.preferred_first_name or sc.legal_first_name or "",
                                sc.last_name or "",
                            ],
                        )
                    )
                    or None
                )

        student_profile_data = (
            (application.data or {}).get("step5-student")
            or (application.data or {}).get("step5")
            or {}
        )
        student_address = student_profile_data.get("address")
        student_city = student_profile_data.get("city")
        student_state = student_profile_data.get("state")
        student_zip_code = student_profile_data.get("zip_code")

        if not student_address:
            student = _application_student_for_prefill(application)
            if student is not None:
                student_address = student.address
                student_city = student.city
                student_state = student.state
                student_zip_code = student.zip_code

        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "handoff_form": handoff_form,
                "mode": mode,
                "welcome_back": welcome_back,
                "has_secondary": has_secondary,
                "secondary_name": secondary_name,
                "student_address": student_address,
                "student_city": student_city,
                "student_state": student_state,
                "student_zip_code": student_zip_code,
                "current_step": 7,
                "total_steps": TOTAL_STEPS,
            },
        )


# ---------------------------------------------------------------------------
# Swap primary / secondary parent data (POST only).
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class SwapParentsView(View):
    """Swap the saved step7 (primary) and step8 (secondary) parent data.

    Only meaningful when both steps have already been filled in (e.g. a
    returning student whose contacts are pre-filled).  After the swap the
    user is redirected back to whichever step they came from (``next``
    query-param, defaulting to step 7).
    """

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        using = application._state.db
        response = None
        handoff_required = None
        with transaction.atomic(using=using):
            current = get_object_or_404(
                _locked_application_queryset(
                    using, application.pk, application.organization_id
                )
            )
            guard = _require_verified_email(request, current)
            if guard is not None:
                response = guard
            elif not _is_handoff_authorized(request, current):
                handoff_required = current
            else:
                current.normalize_step_data(save=False)
                data = dict(current.data or {})
                step7 = data.get("step7-primaryparent") or {}
                step8 = data.get("step8-secondaryparent") or {}

                # Returning-family prefills aren't saved until each step is
                # submitted, so hydrate missing sides before swapping.
                if not step7 or not step8:
                    student = _application_student_for_prefill(current)
                    if student:
                        primary_relationship = _student_contact_relationship(
                            student, "primary", current.organization_id
                        )
                        if not step7 and primary_relationship is not None:
                            step7 = adult_to_prefill(
                                primary_relationship.adult, student=student
                            )
                        secondary_relationship = _student_contact_relationship(
                            student, "secondary", current.organization_id
                        )
                        if not step8 and secondary_relationship is not None:
                            step8 = adult_to_prefill(
                                secondary_relationship.adult, student=student
                            )

                if step7 or step8:
                    data["step7-primaryparent"], data["step8-secondaryparent"] = (
                        step8,
                        step7,
                    )
                    current.data = data
                    current.applicant_progress_at = timezone.now()
                    current.save(
                        update_fields=["data", "applicant_progress_at", "updated_at"]
                    )
                    application.data = current.data
                    messages.success(
                        request,
                        "Primary and secondary parent / guardian information has been swapped.",
                    )

        if response is not None:
            return response
        if handoff_required is not None:
            return render(
                request,
                "applications/handoff_required.html",
                {"application": handoff_required},
            )

        next_step = request.POST.get("next", "7")
        if next_step == "8":
            return redirect("apply_step8", application_id=application.application_id)
        return redirect("apply_step7", application_id=application.application_id)


# ---------------------------------------------------------------------------
# Step 7: secondary parent / guardian (required, no email verification).
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step8SecondaryParentView(View):
    template_name = "applications/step8_secondary_parent.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        student_emails = get_student_emails(application)
        if application.profile_workflow_version == 1:
            other_parent_email = _guardian_draft_email(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
        else:
            other_parent_email = (
                (application.data or {}).get("step7-primaryparent") or {}
            ).get("email")
        form = ParentInfoForm(
            initial=self._initial(application),
            require_email=False,
            require_address=False,
            student_emails=student_emails,
            other_parent_email=other_parent_email,
        )
        return self._render(request, application, form)

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        student_emails = get_student_emails(application)
        if application.profile_workflow_version == 1:
            other_parent_email = _guardian_draft_email(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
        else:
            other_parent_email = (
                (application.data or {}).get("step7-primaryparent") or {}
            ).get("email")
        form = ParentInfoForm(
            request.POST,
            require_email=False,
            require_address=False,
            student_emails=student_emails,
            other_parent_email=other_parent_email,
        )
        if not form.is_valid():
            return self._render(request, application, form)

        if application.profile_workflow_version == 1:
            return self._post_structured(request, application, form)

        payload = _sanitize_payload(form.cleaned_data)

        student_email_context = _student_email_context(application)

        def validate_current(current):
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the contact information and submit it again.",
                )
            elif _student_email_context(current) != student_email_context:
                form.add_error(
                    None,
                    "The student contact information changed while this form was "
                    "being saved. Please review the contact information and submit "
                    "it again.",
                )
            else:
                primary_guardian_data = (current.data or {}).get(
                    "step7-primaryparent"
                ) or {}
                if form.email_matches_other_parent(primary_guardian_data.get("email")):
                    form.add_error("email", ParentInfoForm.DUPLICATE_PARENT_EMAIL_ERROR)
                else:
                    p1_opt = primary_guardian_data.get("email_updates", False)
                    p2_opt = form.cleaned_data.get("email_updates", False)
                    if not primary_guardian_data or p1_opt or p2_opt:
                        return None
                    form.add_error(
                        None,
                        "At least one adult contact must opt in to receiving email "
                        "updates from this organization. Please check the box on "
                        "this page or go back and check it on the primary contact "
                        "page.",
                    )
            return self._render(request, current, form)

        response = _save_step_data(
            application,
            "step8-secondaryparent",
            payload,
            next_step=9,
            validate_current=validate_current,
        )
        if response is not None:
            return response
        return redirect("apply_step9", application_id=application.application_id)

    def _post_structured(self, request, application, form):
        using = application._state.db
        cleaned = form.cleaned_data
        with transaction.atomic(using=using):
            current = get_object_or_404(
                _locked_application_queryset(
                    using, application.pk, application.organization_id
                )
            )
            guard = _step_write_guard(request, current, application)
            if guard is not None:
                return guard
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while this form was being saved. "
                    "Please review the contact information and submit it again.",
                )
                return self._render(request, current, form)
            student_draft = (
                ApplicationStudentDraft.objects.using(using)
                .filter(application=current)
                .first()
            )
            guardian_draft, _created = ApplicationGuardianDraft.objects.using(
                using
            ).update_or_create(
                application=current,
                slot=ApplicationGuardianDraft.Slot.SECONDARY,
                defaults=dict(
                    organization=current.organization,
                    presence=ApplicationGuardianDraft.Presence.PRESENT,
                    legal_first_name=cleaned.get("legal_first_name") or "",
                    preferred_first_name=cleaned.get("preferred_first_name") or "",
                    last_name=cleaned.get("last_name") or "",
                    pronouns=cleaned.get("pronouns") or "",
                    relationship_to_student=cleaned.get("relationship_to_student")
                    or "",
                    specific_relationship=cleaned.get("specific_relationship") or "",
                    email=cleaned.get("email") or "",
                    address=cleaned.get("address") or "",
                    city=cleaned.get("city") or "",
                    state=cleaned.get("state") or "",
                    zip_code=cleaned.get("zip_code") or "",
                    phone_number=cleaned.get("phone_number") or "",
                    phone_type=cleaned.get("phone_type") or "",
                    can_receive_texts=bool(cleaned.get("can_receive_texts")),
                    email_updates=bool(cleaned.get("email_updates")),
                ),
            )
            sync_guardian_identity(
                current, guardian_draft, request=request, using=using
            )
            if student_draft is not None:
                sync_guardian_relationship_proposal(
                    current,
                    student_draft=student_draft,
                    guardian_draft=guardian_draft,
                    using=using,
                )
            current.current_step = max(current.current_step, 9)
            current.applicant_progress_at = timezone.now()
            current.save(
                using=using,
                update_fields=["current_step", "applicant_progress_at", "updated_at"],
            )
            touch_identity_proposal_baselines(current, using=using)
        return redirect("apply_step9", application_id=application.application_id)

    def _initial(self, application):
        if application.profile_workflow_version == 1:
            return _guardian_draft_initial(
                application, ApplicationGuardianDraft.Slot.SECONDARY
            )
        saved = (application.data or {}).get("step8-secondaryparent") or {}

        # If we have actual form data, return it regardless of _skipped
        data = {k: v for k, v in saved.items() if not k.startswith("_")}
        if data:
            return data

        # If we only have underscore-prefixed keys (like _skipped),
        # and _skipped is true, don't prefill.
        if saved.get("_skipped"):
            return {}

        # Prefill from an existing secondary contact only after identifying
        # the saved student through the verified applicant.
        student = _application_student_for_prefill(application)
        if student is not None:
            relationship = _student_contact_relationship(
                student, "secondary", application.organization_id
            )
            if relationship is not None:
                return adult_to_prefill(relationship.adult, student=student)
        return {}

    def _render(self, request, application, form):
        wizard_data = application.data or {}
        student_profile_data = (
            wizard_data.get("step5-student") or wizard_data.get("step5") or {}
        )
        student_address = student_profile_data.get("address")
        student_city = student_profile_data.get("city")
        student_state = student_profile_data.get("state")
        student_zip_code = student_profile_data.get("zip_code")

        if not student_address:
            student = _application_student_for_prefill(application)
            if student is not None:
                student_address = student.address
                student_city = student.city
                student_state = student.state
                student_zip_code = student.zip_code

        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "student_address": student_address,
                "student_city": student_city,
                "student_state": student_state,
                "student_zip_code": student_zip_code,
                "current_step": 8,
                "total_steps": TOTAL_STEPS,
            },
        )


# ---------------------------------------------------------------------------
# Step 9: final confirmation + submission.
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
class Step9ConfirmView(View):
    template_name = "applications/step9_confirm.html"

    def get(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        try:
            snapshot, needs_question_step = self._confirmation_snapshot(application)
        except ValueError as exc:
            form = ConfirmSubmitForm()
            form.is_valid()
            form.add_error(None, str(exc))
            return self._render(request, application, form, custom_snapshot=[])
        if needs_question_step:
            return redirect("apply_step6", application_id=application.application_id)
        return self._render(
            request, application, ConfirmSubmitForm(), custom_snapshot=snapshot
        )

    def post(self, request, application_id: str):
        application = _get_application_or_404(application_id, request.organization)
        guard = _require_verified_email(request, application)
        if guard is not None:
            return guard

        if not _is_handoff_authorized(request, application):
            return render(
                request,
                "applications/handoff_required.html",
                {"application": application},
            )

        form = ConfirmSubmitForm(request.POST)
        if not form.is_valid():
            return self._render(request, application, form)

        using = application._state.db
        with transaction.atomic(using=using):
            current = get_object_or_404(
                Application.objects.using(using)
                .for_organization(request.organization)
                .select_for_update()
                .filter(superseded_at__isnull=True),
                pk=application.pk,
            )
            locked_redirect = _locked_application_redirect(current)
            if locked_redirect is not None:
                return locked_redirect
            guard = _require_verified_email(request, current)
            if guard is not None:
                return guard
            if not _is_handoff_authorized(request, current):
                return render(
                    request,
                    "applications/handoff_required.html",
                    {"application": current},
                )
            if current.program_id != application.program_id:
                form.add_error(
                    None,
                    "The selected program changed while you were confirming. "
                    "Please review the application before submitting again.",
                )
                return self._render(request, current, form)
            if current.profile_workflow_version != application.profile_workflow_version:
                form.add_error(
                    None,
                    "The application workflow changed while you were confirming. "
                    "Please review the application before submitting again.",
                )
                return self._render(request, current, form)

            try:
                snapshot, needs_question_step = self._confirmation_snapshot(current)
            except ValueError as exc:
                form.add_error(None, str(exc))
                return self._render(request, current, form, custom_snapshot=[])
            if needs_question_step:
                return redirect("apply_step6", application_id=current.application_id)
            try:
                if current.profile_workflow_version == 1:
                    validate_structured_application_answers(current, using=using)
                else:
                    validate_custom_question_snapshot(snapshot, require_answers=True)
            except ValueError as exc:
                form.add_error(None, str(exc))
                return self._render(request, current, form, custom_snapshot=snapshot)

            # Ensure at least one parent opted in to notifications.
            if current.profile_workflow_version == 1:
                primary_draft = _present_guardian_draft(
                    current, ApplicationGuardianDraft.Slot.PRIMARY, using=using
                )
                secondary_draft = _present_guardian_draft(
                    current, ApplicationGuardianDraft.Slot.SECONDARY, using=using
                )
                p1_opt = bool(primary_draft and primary_draft.email_updates)
                p2_opt = bool(secondary_draft and secondary_draft.email_updates)
            else:
                data = current.data or {}
                p1_opt = (data.get("step7-primaryparent") or {}).get(
                    "email_updates", False
                )
                p2_opt = (data.get("step8-secondaryparent") or {}).get(
                    "email_updates", False
                )
            if not p1_opt and not p2_opt:
                form.add_error(
                    None,
                    "At least one parent or guardian must opt in to receiving email "
                    "updates from this organization.",
                )
                return self._render(request, current, form)

            current.status = Application.Status.SUBMITTED
            current.submitted_at = timezone.now()
            current.current_step = 10
            current.applicant_progress_at = timezone.now()
            current.save(
                update_fields=[
                    "status",
                    "submitted_at",
                    "current_step",
                    "applicant_progress_at",
                    "updated_at",
                ]
            )
            if current.profile_workflow_version == 1:
                touch_identity_proposal_baselines(current, using=using)
            application = current

        try:
            send_application_submitted_email(application, request=request)
        except Exception:
            from .utils import logger

            logger.exception(
                "Failed to send submitted email for %s",
                application.application_id,
            )
        try:
            send_application_documents_required_email(application, request=request)
        except Exception:
            from .utils import logger

            logger.exception(
                "Failed to send required-document notice for %s",
                application.application_id,
            )
        try:
            send_lead_notification_email(application, request=request)
        except Exception:
            from .utils import logger

            logger.exception(
                "Failed to send lead notification for %s",
                application.application_id,
            )

        return redirect("apply_submitted", application_id=application.application_id)

    @staticmethod
    def _confirmation_snapshot(application):
        if application.profile_workflow_version == 1:
            snapshot = structured_question_snapshot(application)
            if snapshot is None:
                return [], True
            return snapshot, False
        data = application.data
        if not isinstance(data, dict):
            raise ValueError("Application answer data is malformed.")
        has_snapshot = "step6-custom" in data
        has_owner = "_custom_question_program_id" in data
        if has_snapshot != has_owner:
            raise ValueError("Custom application question ownership is missing.")
        if not has_snapshot:
            if application.program_id and build_custom_question_snapshot(application):
                return [], True
            return [], False
        owner_id = data["_custom_question_program_id"]
        if (
            type(owner_id) is not int
            or owner_id != application.program_id
            or application.program_id is None
        ):
            raise ValueError("Custom questions belong to a different program.")
        snapshot = data["step6-custom"]
        validate_custom_question_snapshot(snapshot)
        return snapshot, False

    def _render(self, request, application, form, custom_snapshot=None):
        wizard_data = application.data if isinstance(application.data, dict) else {}
        custom_snapshot_error = None
        experience_answers = wizard_data.get("step6-experience") or {}
        if application.profile_workflow_version == 1:
            try:
                experience_answers = structured_fixed_experience_answers(application)
            except ValueError as exc:
                experience_answers = {}
                custom_snapshot_error = str(exc)
        if custom_snapshot is None:
            try:
                custom_snapshot, needs_question_step = self._confirmation_snapshot(
                    application
                )
                if needs_question_step:
                    custom_snapshot_error = (
                        "Please complete the program-specific questions before "
                        "submitting your application."
                    )
                    custom_snapshot = []
            except ValueError as exc:
                custom_snapshot = []
                custom_snapshot_error = str(exc)

        if application.profile_workflow_version == 1:
            # Steps 5, 7 and 8 save typed drafts rather than JSON `data` for
            # this version, so the review page reads the same typed records
            # instead of (empty) legacy keys.
            student_draft = ApplicationStudentDraft.objects.filter(
                application=application
            ).first()
            student_profile_data = (
                _student_draft_display_fields(student_draft)
                if student_draft is not None
                else {}
            )
            step5_school_not_listed = bool(
                student_draft is not None and student_draft.school_not_listed
            )
            primary_guardian_data = _guardian_draft_initial(
                application, ApplicationGuardianDraft.Slot.PRIMARY
            )
            secondary_guardian_data = _guardian_draft_initial(
                application, ApplicationGuardianDraft.Slot.SECONDARY
            )
            step8_skipped = not secondary_guardian_data
        else:
            student_profile_data = wizard_data.get("step5-student") or {}
            step5_school_not_listed = bool(
                student_profile_data.get("_school_not_listed")
            )
            primary_guardian_data = wizard_data.get("step7-primaryparent") or {}
            secondary_guardian_data = wizard_data.get("step8-secondaryparent") or {}
            step8_skipped = bool(secondary_guardian_data.get("_skipped"))

        return render(
            request,
            self.template_name,
            {
                "application": application,
                "form": form,
                "step5_data": student_profile_data,
                "step6_data": experience_answers,
                "step6_custom_data": custom_snapshot,
                "custom_snapshot_error": custom_snapshot_error,
                "step7_data": primary_guardian_data,
                "step8_data": secondary_guardian_data,
                "step8_skipped": step8_skipped,
                "step5_school_not_listed": step5_school_not_listed,
                "current_step": 9,
                "total_steps": TOTAL_STEPS,
            },
        )
