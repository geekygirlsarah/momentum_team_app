"""Shared helpers used across the application wizard views."""

from __future__ import annotations

import logging

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from programs.utils import calculate_grade

from ..models import Application, normalize_step_keys
from ..services import (
    find_existing_mentor_by_email,
    find_unique_student_by_email,
    send_otp_email,
    student_to_prefill,
)

logger = logging.getLogger(__name__)

TOTAL_STEPS = 10  # Student/parent wizard step count.
MENTOR_TOTAL_STEPS = 6  # Mentor wizard step count.


def _is_mentor(application: Application) -> bool:
    return application.applicant_type == Application.Type.MENTOR


def _mentor_progress(view_key: str) -> tuple[int, int]:
    """Return (current_step, total_steps) for a mentor wizard page."""
    mapping = {
        "step2": 1,
        "step4": 2,
        "mentor_info": 3,
        "mentor_clearance_interest": 4,
        "mentor_clearance_detail": 5,
        "mentor_confirm": 6,
        "submitted": 6,
    }
    return mapping.get(view_key, 1), MENTOR_TOTAL_STEPS


def _require_organization(request):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    return organization


def _get_application_or_404(application_id: str, organization) -> Application:
    if organization is None:
        raise Http404
    application = get_object_or_404(
        Application.objects.for_organization(organization)
        .filter(superseded_at__isnull=True)
        .select_related("program"),
        application_id=(application_id or "").upper(),
    )
    if (
        application.program_id
        and application.program.organization_id != organization.pk
    ):
        raise Http404
    return application


def _issue_and_send(application: Application, request) -> bool:
    """Generate, store and email a fresh OTP. Returns whether it succeeded."""
    try:
        code = application.issue_otp()
        send_otp_email(application, code, request=request)
        return True
    except Exception:
        logger.exception(
            "Failed to send OTP for application %s", application.application_id
        )
        return False


def _redirect_to_current_step(application: Application):
    """After resume, send the user to the step they were last on."""
    # Mentor branch: no Step 3 program, no Steps 5/6/7. Map differently.
    if _is_mentor(application):
        step_number = application.current_step or 1
        if application.status in (
            Application.Status.SUBMITTED,
            Application.Status.APPROVED,
            Application.Status.APPROVED_SIGNED,
            Application.Status.CONVERTED,
        ):
            return redirect(
                "apply_submitted", application_id=application.application_id
            )
        if step_number <= 2:
            return redirect("apply_step2", application_id=application.application_id)
        if not application.email_is_verified:
            return redirect("apply_step3", application_id=application.application_id)
        wizard_data = application.data or {}
        if not wizard_data.get("mentor_info"):
            return redirect(
                "apply_mentor_info", application_id=application.application_id
            )
        if not wizard_data.get("mentor_clearance_interest"):
            return redirect(
                "apply_mentor_clearance_interest",
                application_id=application.application_id,
            )
        if wizard_data.get("mentor_clearance_interest", {}).get(
            "interested"
        ) == "yes" and not wizard_data.get("mentor_clearance_detail"):
            return redirect(
                "apply_mentor_clearance_detail",
                application_id=application.application_id,
            )
        return redirect(
            "apply_mentor_confirm", application_id=application.application_id
        )

    step_number = max(1, min(application.current_step, TOTAL_STEPS))
    name_map = {
        2: "apply_step2",
        3: "apply_step3",
        4: "apply_step4",
        5: "apply_step5",
        6: "apply_step6",
        7: "apply_step7",
        8: "apply_step8",
        9: "apply_step9",
    }
    if step_number in name_map:
        return redirect(
            name_map[step_number], application_id=application.application_id
        )
    if step_number >= 10:
        # Approved applicants jump straight to the signed-documents page.
        # Everyone else lands on the post-submit confirmation page.
        if application.status in (
            Application.Status.APPROVED,
            Application.Status.APPROVED_SIGNED,
        ):
            return redirect("apply_step10", application_id=application.application_id)
        return redirect("apply_submitted", application_id=application.application_id)
    return redirect("apply_start")


def _redirect_after_email_verified(application: Application):
    """Determine where to send the user immediately after email verification."""
    if _is_mentor(application):
        if find_existing_mentor_by_email(
            application.email, organization=application.organization
        ):
            return redirect(
                "apply_mentor_blocked", application_id=application.application_id
            )
        return redirect("apply_mentor_info", application_id=application.application_id)
    return redirect("apply_step4", application_id=application.application_id)


def _require_verified_email(request, application: Application):
    locked_redirect = _locked_application_redirect(application)
    if locked_redirect is not None:
        return locked_redirect
    from .browser import _require_browser_access

    guard = _require_browser_access(request, application, allow_bootstrap=True)
    if guard is not None:
        return guard
    if not application.email_is_verified:
        return redirect("apply_step3", application_id=application.application_id)
    return None


def _locked_application_redirect(application: Application):
    if application.status in (
        Application.Status.APPROVED,
        Application.Status.APPROVED_SIGNED,
    ):
        if _is_mentor(application):
            return redirect(
                "apply_submitted", application_id=application.application_id
            )
        return redirect("apply_step10", application_id=application.application_id)
    if application.status in (
        Application.Status.SUBMITTED,
        Application.Status.CONVERTED,
        Application.Status.DECLINED,
    ):
        return redirect("apply_submitted", application_id=application.application_id)
    return None


def _is_handoff_authorized(request, application: Application) -> bool:
    """Check if the current session is authorized to access handed-off steps.

    Required when a student-initiated application has been handed off to a
    parent (status=AWAITING_PARENT).
    """
    if application.status != Application.Status.AWAITING_PARENT:
        return True
    if application.applicant_type != Application.Type.STUDENT:
        return True

    expected = application.handoff_token
    if not expected:
        from .browser import _has_browser_access

        return _has_browser_access(request, application)

    session_token = request.session.get(f"handoff_token_{application.application_id}")
    return bool(session_token and session_token == expected)


def _auto_authorize_handoff(request, application: Application) -> None:
    """Let a logged-in parent resume an AWAITING_PARENT application.

    When the signed-in adult's email matches the handoff recipient (or a
    parent already listed on the application), grant the same session token
    that an emailed resume link would provide so the dashboard's "Resume
    application" button works without re-emailing.
    """
    if application.status != Application.Status.AWAITING_PARENT:
        return
    token = application.handoff_token
    if not token:
        return
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return
    adult = getattr(user, "adult_profile", None)
    if adult is None or adult.organization_id != application.organization_id:
        return
    adult_emails = {
        email.strip().lower()
        for email in (adult.personal_email, adult.andrew_email)
        if email
    }
    if not adult_emails:
        return
    wizard_data = application.data or {}
    parent_emails = {
        (wizard_data.get("step7_handoff") or {}).get("parent_email"),
        (wizard_data.get("step7-primaryparent") or {}).get("email"),
        (wizard_data.get("step8-secondaryparent") or {}).get("email"),
    }
    parent_emails = {e.strip().lower() for e in parent_emails if e}
    if adult_emails & parent_emails:
        request.session[f"handoff_token_{application.application_id}"] = token


def _save_step_data(
    application: Application,
    key: str,
    payload: dict,
    next_step: int,
    remove_keys=(),
    validate_current=None,
    wizard_data_updates=None,
):
    """Persist a step's cleaned data into ``application.data`` and bump
    ``current_step`` if needed.
    """
    using = application._state.db
    with transaction.atomic(using=using):
        current = (
            Application.objects.using(using)
            .select_for_update()
            .get(
                pk=application.pk,
                organization_id=application.organization_id,
                superseded_at__isnull=True,
            )
        )
        if validate_current is not None:
            response = validate_current(current)
            if response is not None:
                return response
        wizard_data = dict(normalize_step_keys(current.data) or {})
        for remove_key in remove_keys:
            wizard_data.pop(remove_key, None)
        wizard_data[key] = payload
        wizard_data.update(wizard_data_updates or {})
        current.data = wizard_data
        current.current_step = max(current.current_step, next_step)
        current.applicant_progress_at = timezone.now()
        current.save(
            update_fields=[
                "data",
                "current_step",
                "applicant_progress_at",
                "updated_at",
            ]
        )
        application.data = current.data
        application.current_step = current.current_step
        application.applicant_progress_at = current.applicant_progress_at
    return None


def _sanitize_payload(cleaned_data: dict) -> dict:
    """Prepare form.cleaned_data for storage in JSONField.
    - Dates/datetimes -> ISO string
    - QuerySets (from ModelMultipleChoice) -> list of PKs
    - Model instances (from ModelChoiceField) -> PK
    """
    payload = {}
    for k, v in cleaned_data.items():
        if hasattr(v, "isoformat"):
            payload[k] = v.isoformat()
        elif hasattr(v, "values_list"):
            # ModelMultipleChoiceField returns a QuerySet
            payload[k] = list(v.values_list("pk", flat=True))
        elif hasattr(v, "pk"):
            # ModelChoiceField returns a single model instance
            payload[k] = v.pk
        else:
            payload[k] = v
    return payload


def _student_initial_for(application: Application) -> dict:
    """Build the initial dict for the StudentInfoForm based on prior step
    data, then existing-record lookup, then bare email-only defaults."""
    saved = normalize_step_keys(application.data).get("step5-student") or {}
    if saved:
        saved = dict(saved)
        from ..forms import HOMESCHOOLED, NOT_LISTED_SCHOOL

        school_name = (saved.get("school_name") or "").strip()
        if saved.get("is_homeschooled") or school_name == HOMESCHOOLED:
            saved["school_name"] = HOMESCHOOLED
        elif saved.get("_school_not_listed"):
            saved["school_name"] = NOT_LISTED_SCHOOL
        elif school_name and school_name != NOT_LISTED_SCHOOL:
            from programs.models import NCESSchool

            if NCESSchool.objects.filter(pk=school_name).exists():
                saved["school_name_other"] = ""
            else:
                saved["school_name"] = NOT_LISTED_SCHOOL
                saved["school_name_other"] = (
                    saved.get("school_name_other") or school_name
                )
        # If we have graduation_year, calculate grade back
        if "graduation_year" in saved and "grade" not in saved:
            ref_date = (
                application.program.start_date
                if application and application.program
                else None
            )
            grade = calculate_grade(saved["graduation_year"], ref_date)
            if grade is not None:
                saved["grade"] = grade
        return saved
    # Try to prefill from an existing Student record.
    if application.applicant_type == Application.Type.STUDENT:
        existing = find_unique_student_by_email(
            application.email, organization=application.organization
        )
        if existing:
            initial = student_to_prefill(existing)
            initial["personal_email"] = application.email
            # Calculate grade from graduation year based on program start date
            if existing.graduation_year:
                ref_date = (
                    application.program.start_date
                    if application and application.program
                    else None
                )
                grade = calculate_grade(existing.graduation_year, ref_date)
                if grade is not None:
                    initial["grade"] = grade
            return initial
        return {"personal_email": application.email}
    # Parent: prefill is decided by ChooseExistingStudent flow.
    return {}


def _require_mentor(application: Application):
    """Redirect non-mentor applicants back to their own flow."""
    if not _is_mentor(application):
        return _redirect_to_current_step(application)
    return None


def _require_mentor_verified(request, application: Application):
    """Mentor pages past OTP require a verified email + mentor type."""
    locked_redirect = _locked_application_redirect(application)
    if locked_redirect is not None:
        return locked_redirect
    guard = _require_mentor(application)
    if guard is not None:
        return guard
    from .browser import _require_browser_access

    guard = _require_browser_access(request, application)
    if guard is not None:
        return guard
    if not application.email_is_verified:
        return redirect("apply_step3", application_id=application.application_id)
    # Block existing-mentor applicants from continuing past OTP.
    if find_existing_mentor_by_email(
        application.email, organization=application.organization
    ):
        return redirect(
            "apply_mentor_blocked", application_id=application.application_id
        )
    return None
