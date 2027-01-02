"""Email + helper services for the application wizard."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Iterable, List, Optional

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.db.models.functions import Trim
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.service import log_event
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    ProgramDocument,
    Student,
)
from programs.utils.notifications import get_local_lead_mentor_notification_emails

from .models import (
    Application,
    ApplicationDocumentSubmission,
    normalize_step_keys,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ApplicationIdentityResolution:
    status: str
    profile: Optional[Student | Adult] = None


def normalize_email(email: str) -> str:
    """Normalize an email address by lowering and stripping whitespace."""
    if not email:
        return ""
    return email.strip().lower()


def _from_email(organization=None) -> str:
    from organizations.sending_domains import require_approved_sender
    from organizations.utils import get_organization_email_settings

    organization_email_settings = get_organization_email_settings(
        organization, raise_database_errors=organization is not None
    )
    email = (
        organization_email_settings.get("notification_from_email")
        or getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
        or getattr(settings, "DEFAULT_FROM_EMAIL", "")
        or "no-reply@example.com"
    )
    name = organization_email_settings.get("sender_display_name") or getattr(
        settings, "DEFAULT_FROM_NAME", None
    )
    if name and "<" not in email:
        email = f'"{name}" <{email}>'
    return require_approved_sender(organization, email)


def _build_application_email_context(
    application: Optional[Application] = None, extra_context: Optional[dict] = None
) -> dict:
    from organizations.utils import get_organization_email_settings

    org = application.organization if application else None
    organization_email_settings = get_organization_email_settings(org)
    email_context = {
        "org_email_settings": organization_email_settings,
        "organization": org,
    }
    if application:
        email_context["application"] = application
    if extra_context:
        email_context.update(extra_context)
    return email_context


def _absolute_apply_url(request, application: Application) -> str:
    """Build an absolute URL the applicant can use to resume."""
    path = reverse(
        "apply_resume_link", kwargs={"application_id": application.application_id}
    )
    return _application_email_url(application, path)


def _application_email_url(application: Application, path: str) -> str:
    from organizations.utils import get_organization_url

    if not application.organization_id:
        return ""
    base_url = get_organization_url(application.organization)
    return f"{base_url}{path}" if base_url else ""


def _should_send_async() -> bool:
    """Backgrounding emails is a workaround for low-CPU environments (Render free tier).
    In tests, we want synchronous delivery to avoid race conditions in assertions.
    """

    if (
        settings.MAILERS.get("default", {}).get("BACKEND", "")
        == "django.core.mail.backends.locmem.EmailBackend"
    ):
        return False
    # If the user has a custom setting, respect it
    return getattr(settings, "EMAIL_ASYNC", True)


def _send_html_email(
    subject: str,
    text_body: str,
    html_body: Optional[str],
    recipients: List[str],
    organization=None,
    request=None,
    history_category="application_notification",
    retain_history_body=True,
) -> None:
    if not recipients:
        return

    from organizations.utils import get_organization_email_settings

    organization_email_settings = get_organization_email_settings(organization)
    reply_to = organization_email_settings.get("reply_to_email") or getattr(
        settings, "DEFAULT_REPLY_TO_EMAIL", None
    )
    reply_to_list = [reply_to] if reply_to else None
    from_addr = _from_email(organization)

    def _do_send(close_connections: bool = False):
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=from_addr,
            to=recipients,
            reply_to=reply_to_list,
        )
        if html_body:
            msg.attach_alternative(html_body, "text/html")
        from programs.utils.email_history import send_messages_with_history
        from programs.utils.notifications import _mark_delivery_tracking

        initiated_by = getattr(request, "user", None)
        if not getattr(initiated_by, "is_authenticated", False):
            initiated_by = None
        _mark_delivery_tracking(
            msg,
            organization,
            history_category=history_category,
            history_initiated_by=initiated_by,
            retain_history_body=retain_history_body,
        )
        try:
            send_messages_with_history([msg])
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Application email dispatch failed (%s).", type(exc).__name__)
        finally:
            # Only close connections from a background thread. The thread-local
            # connection must be released before the thread exits, but closing
            # connections synchronously (e.g. inside tests) can drop a live
            # transaction's connection.
            if close_connections:
                close_old_connections()

    if _should_send_async():
        threading.Thread(
            target=_do_send,
            kwargs={"close_connections": True},
            name=f"html-email-{subject[:20]}",
        ).start()
    else:
        _do_send()


def send_otp_email(
    application: Application, code: str, request=None, recipient=None
) -> None:
    """Email an OTP code to the specified recipient or application email."""
    email = recipient if recipient is not None else application.email
    if not email:
        logger.warning(
            "Refusing to send OTP for application %s: no email on file",
            application.application_id,
        )
        return

    resume_url = _absolute_apply_url(request, application)
    email_context = _build_application_email_context(
        application,
        {
            "code": code,
            "resume_url": resume_url,
        },
    )
    subject = render_to_string(
        "account/email/login_code_subject.txt", email_context
    ).strip()
    subject = "".join(subject.splitlines())
    text_body = render_to_string("account/email/login_code_message.txt", email_context)
    html_body = render_to_string("account/email/login_code_message.html", email_context)

    _send_html_email(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        recipients=[email],
        organization=application.organization,
        request=request,
        history_category="otp",
        retain_history_body=False,
    )


def get_program_buckets(organization=None):
    """Return (future, current, past) program querysets for the wizard.

    - future: applications open based on applications_open/close dates,
      or falling back to start_date in the future.
    - current: started already and not ended — applications closed.
    - past: ended.
    """

    today = timezone.localdate()
    if organization is None:
        return Program.objects.none(), Program.objects.none(), Program.objects.none()
    active_programs = Program.objects.for_organization(organization).filter(active=True)

    # Applications are open if:
    # 1. Any application date is set AND today is within the range.
    # 2. NO application date is set AND the program hasn't started yet.
    has_dates_q = Q(applications_open__isnull=False) | Q(
        applications_close__isnull=False
    )
    dates_match_q = (
        Q(applications_open__isnull=True) | Q(applications_open__lte=today)
    ) & (Q(applications_close__isnull=True) | Q(applications_close__gte=today))
    fallback_q = (
        Q(applications_open__isnull=True)
        & Q(applications_close__isnull=True)
        & Q(start_date__gt=today)
    )

    future = active_programs.filter(
        (has_dates_q & dates_match_q) | fallback_q
    ).order_by("-start_date", "name")

    current = (
        active_programs.filter(start_date__lte=today)
        .exclude(end_date__lt=today)
        .exclude(pk__in=future)
        .order_by("-end_date", "name")
    )

    past = (
        Program.objects.for_organization(organization)
        .filter(end_date__lt=today)
        .order_by("-end_date", "name")
    )
    return future, current, past


def emails_for_lookup(application: Application) -> Iterable[str]:
    """Emails to check against existing Student/Adult records.

    For students we should check the personal email *and* the Andrew email.
    Phase 1 only collects one email; this is a hook for later phases.
    """
    if application.email:
        yield application.email


def get_student_emails(application: Application) -> List[str]:
    """Collect all emails that might belong to the student in this application.
    Used to prevent students from using their own email for a parent.
    """
    emails = []
    # If the applicant is a student, the application email is theirs.
    if application.applicant_type == Application.Type.STUDENT and application.email:
        emails.append(application.email)

    # Check step 5 data (student info)
    student_profile_data = (application.data or {}).get("step5-student", {})
    personal_email = student_profile_data.get("personal_email")
    if personal_email:
        emails.append(personal_email)

    return list(set(emails))


# ---------------------------------------------------------------------------
# Lookup / prefill helpers (Step 5+)
# ---------------------------------------------------------------------------


def find_student_by_email(email: str, organization=None):
    """Find a Student whose personal_email or org_email matches.

    Case-insensitive. Returns the first match or ``None``.
    """
    if not email or organization is None:
        return None
    return (
        Student.objects.for_organization(organization)
        .filter(Q(personal_email__iexact=email) | Q(org_email__iexact=email))
        .first()
    )


def find_adult_by_email(email: str, organization=None):
    """Find an Adult whose personal_email or org_email matches.

    When multiple Adults share the same email (e.g. a mother and father), prefer
    the one who is already a primary_contact for at least one student, since the
    person filling out the application is most likely the primary contact.
    """
    if not email or organization is None:
        return None
    from django.db.models import Exists, OuterRef

    from programs.models import Student

    qs = Adult.objects.for_organization(organization).filter(
        Q(personal_email__iexact=email) | Q(org_email__iexact=email)
    )
    # Prefer primary contacts over secondary/unlinked adults.
    is_primary_for = Student.objects.for_organization(organization).filter(
        primary_contact_relationship__adult=OuterRef("pk"),
        primary_contact_relationship__organization=organization,
    )
    primary = qs.filter(Exists(is_primary_for)).first()
    if primary is not None:
        return primary
    return qs.first()


def _find_unique_application_person_by_email(email: str, organization=None):
    """Return a sole tenant-owned Student or Adult match, otherwise ``None``."""
    return resolve_application_person_identity(email, organization).profile


def resolve_application_person_identity(
    email: str, organization=None
) -> ApplicationIdentityResolution:
    """Classify an email without choosing between multiple tenant profiles."""
    email = normalize_email(email)
    if not email or organization is None:
        return ApplicationIdentityResolution("no_match")

    email_filter = Q(normalized_personal_email__iexact=email) | Q(
        normalized_org_email__iexact=email
    )
    students = list(
        Student.objects.for_organization(organization)
        .alias(
            normalized_personal_email=Trim("personal_email"),
            normalized_org_email=Trim("org_email"),
        )
        .filter(email_filter)
        .order_by("pk")[:2]
    )
    adults = list(
        Adult.objects.for_organization(organization)
        .alias(
            normalized_personal_email=Trim("personal_email"),
            normalized_org_email=Trim("org_email"),
        )
        .filter(email_filter)
        .order_by("pk")[:2]
    )
    if len(students) + len(adults) != 1:
        status = "ambiguous" if students or adults else "no_match"
        return ApplicationIdentityResolution(status)
    return ApplicationIdentityResolution(
        "unique", students[0] if students else adults[0]
    )


def find_application_person_candidates(email: str, organization=None):
    """Return same-organization active people matching an identity-review email."""
    email = normalize_email(email)
    if not email or organization is None:
        return []
    email_filter = Q(normalized_personal_email__iexact=email) | Q(
        normalized_org_email__iexact=email
    )
    candidates = [
        ("student", profile)
        for profile in Student.objects.for_organization(organization)
        .alias(
            normalized_personal_email=Trim("personal_email"),
            normalized_org_email=Trim("org_email"),
        )
        .filter(email_filter)
        .order_by("last_name", "legal_first_name", "pk")
    ]
    candidates.extend(
        ("adult", profile)
        for profile in Adult.objects.for_organization(organization)
        .alias(
            normalized_personal_email=Trim("personal_email"),
            normalized_org_email=Trim("org_email"),
        )
        .filter(email_filter)
        .order_by("last_name", "legal_first_name", "pk")
    )
    return candidates


def find_unique_student_by_email(email: str, organization=None):
    """Return a Student only when the email identifies one person in the tenant."""
    match = _find_unique_application_person_by_email(email, organization)
    return match if isinstance(match, Student) else None


def find_unique_adult_by_email(email: str, organization=None):
    """Return an Adult only when the email identifies one person in the tenant."""
    match = _find_unique_application_person_by_email(email, organization)
    return match if isinstance(match, Adult) else None


def find_existing_mentor_by_email(email: str, organization=None):
    """Return an existing Adult flagged as a mentor matching this email,
    or ``None``. Used to block re-applications by people we already know.
    """
    adult = find_adult_by_email(email, organization=organization)
    if adult is not None and getattr(adult, "is_mentor", False):
        return adult
    return None


PENDING_STATUSES = (
    Application.Status.DRAFT,
    Application.Status.EMAIL_VERIFIED,
    Application.Status.AWAITING_PARENT,
    Application.Status.SUBMITTED,
    Application.Status.APPROVED,
    Application.Status.APPROVED_SIGNED,
)


def applications_for_user(user, organization=None):
    """Return the in-progress applications tied to a logged-in user.

    Matching is identity-based and mirrors ``find_student_by_email`` /
    ``find_adult_by_email``:

    - A student matches applications started with their own personal or
      andrew email.
    - An adult (parent/guardian) additionally matches applications that
      list their email as the primary or secondary parent, applications
      handed off to them (``AWAITING_PARENT``), and applications they
      started themselves.

    Only non-terminal statuses (:data:`PENDING_STATUSES`) are returned,
    newest first. When an organization is supplied, both identity profiles
    and applications must belong to it.
    """
    if not user.is_authenticated:
        return []
    match = Q()
    student = getattr(user, "student_profile", None)
    if student is not None and (
        organization is None or student.organization_id == organization.pk
    ):
        for email in {student.personal_email, student.org_email}:
            if email:
                match |= Q(email__iexact=email)

    adult = getattr(user, "adult_profile", None)
    if adult is not None and (
        organization is None or adult.organization_id == organization.pk
    ):
        for email in {adult.personal_email, adult.org_email}:
            if not email:
                continue
            match |= Q(email__iexact=email)
            match |= Q(**{"data__step7-primaryparent__email__iexact": email})
            match |= Q(**{"data__step8-secondaryparent__email__iexact": email})
            match |= Q(**{"data__step7_handoff__parent_email__iexact": email})

    if not match:
        return []
    applications = Application.objects.filter(
        match,
        status__in=PENDING_STATUSES,
        superseded_at__isnull=True,
    )
    if organization is not None:
        applications = applications.for_organization(organization).filter(
            Q(program__isnull=True) | Q(program__organization=organization)
        )
    return list(applications.select_related("program").order_by("-created_at"))


def students_for_adult(adult, organization=None) -> List:
    """Return the unique students this adult is connected to (primary,
    secondary, or any M2M relation)."""
    if adult is None:
        return []
    organization = organization or getattr(adult, "organization", None)
    if organization is None or adult.organization_id != organization.pk:
        return []
    relationships = (
        AdultStudentRelationship.objects.for_organization(organization)
        .filter(adult=adult, student__organization=organization)
        .select_related("student")
    )
    return list(
        {
            relationship.student_id: relationship.student
            for relationship in relationships
        }.values()
    )


def latest_program_for_student(student) -> Optional[Program]:
    """Return the most recent program this student has been enrolled in,
    or ``None`` if there isn't one.
    """
    if student is None:
        return None
    organization = getattr(student, "organization", None)
    if organization is None:
        return None
    enrollment = (
        Enrollment.objects.for_organization(organization)
        .filter(student=student, program__organization=organization)
        .select_related("program")
        .order_by(
            "-program__start_date",
            "-created_at",
        )
        .first()
    )
    if enrollment is None or enrollment.program is None:
        return None
    return enrollment.program


def latest_program_for_adult(adult) -> Optional[Program]:
    """Return the most recent program any student linked to this adult was enrolled in,
    or ``None``.
    """
    if adult is None:
        return None
    organization = getattr(adult, "organization", None)
    if organization is None:
        return None
    students = students_for_adult(adult, organization=organization)
    enrollment = (
        Enrollment.objects.for_organization(organization)
        .filter(student__in=students, program__organization=organization)
        .select_related("program")
        .order_by(
            "-program__start_date",
            "-created_at",
        )
        .first()
    )
    if enrollment is None or enrollment.program is None:
        return None
    return enrollment.program


def student_to_prefill(student) -> dict:
    """Convert a ``Student`` model into a dict suitable for ``StudentInfoForm``."""
    if student is None:
        return {}

    school_name = ""
    school_name_other = ""
    if student.is_homeschooled:
        from applications.forms import HOMESCHOOLED

        school_name = HOMESCHOOLED
    elif getattr(student, "nces_school_id", None):
        school_name = student.nces_school_id
    elif getattr(student, "school_name_other", None):
        # Unlisted school previously saved as free text.
        from applications.forms import NOT_LISTED_SCHOOL

        school_name = NOT_LISTED_SCHOOL
        school_name_other = student.school_name_other or ""
    elif student.school_id:
        # Legacy org-owned school link (pre-NCES transition): preserve the
        # name as unlisted text until a catalog match is selected.
        from applications.forms import NOT_LISTED_SCHOOL

        school_name = NOT_LISTED_SCHOOL
        school_name_other = student.school.name

    return {
        "legal_first_name": student.legal_first_name or "",
        "preferred_first_name": student.preferred_first_name or "",
        "last_name": student.last_name or "",
        "pronouns": student.pronouns or "",
        "date_of_birth": student.date_of_birth,
        "address": student.address or "",
        "city": student.city or "",
        "state": student.state or "PA",
        "zip_code": student.zip_code or "",
        "personal_email": student.personal_email or "",
        "phone_number": student.phone_number or "",
        "phone_type": student.phone_type or "cell",
        "can_receive_texts": student.can_receive_texts,
        "school_name": school_name,
        "school_name_other": school_name_other,
        "graduation_year": student.graduation_year,
        "tshirt_size": student.tshirt_size or "",
        "allergies": student.allergies or "",
        "dietary_restrictions": student.dietary_restrictions or "",
        "medical_notes": student.medical_notes or "",
    }


def adult_to_prefill(adult, student=None) -> dict:
    """Convert an ``Adult`` model into a dict suitable for ``ParentInfoForm``."""
    if adult is None:
        return {}

    relationship = ""
    specific_relationship = ""
    if student:
        from programs.models import AdultStudentRelationship

        asr = AdultStudentRelationship.objects.filter(
            adult=adult, student=student
        ).first()
        if asr:
            relationship = asr.relationship_to_student
            specific_relationship = asr.specific_relationship

    return {
        "legal_first_name": adult.legal_first_name or "",
        "preferred_first_name": adult.preferred_first_name or "",
        "last_name": adult.last_name or "",
        "pronouns": adult.pronouns or "",
        "relationship_to_student": relationship,
        "specific_relationship": specific_relationship,
        "email": adult.personal_email or "",
        "address": adult.address or "",
        "city": adult.city or "",
        "state": adult.state or "PA",
        "zip_code": adult.zip_code or "",
        "phone_number": adult.phone_number or "",
        "phone_type": adult.phone_type or "cell",
        "can_receive_texts": adult.can_receive_texts,
        "email_updates": adult.email_updates,
    }


# ---------------------------------------------------------------------------
# Additional emails (Steps 6 & 8)
# ---------------------------------------------------------------------------


def send_parent_handoff_email(
    application: Application, parent_email: str, request=None
) -> None:
    """Sent at Step 6 when a student started the application and the parent
    needs to take it over.
    """
    if not parent_email:
        return

    # Use the token-authenticated resume link if available.
    if application.handoff_token:
        path = reverse(
            "apply_resume_link_with_token",
            kwargs={
                "application_id": application.application_id,
                "token": application.handoff_token,
            },
        )
    else:
        path = reverse(
            "apply_resume_link",
            kwargs={"application_id": application.application_id},
        )
    resume_url = _application_email_url(application, path)
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    email_context = _build_application_email_context(
        application,
        {
            "resume_url": resume_url,
        },
    )
    text_body = render_to_string("applications/email/parent_handoff.txt", email_context)
    html_body = render_to_string(
        "applications/email/parent_handoff.html", email_context
    )
    _send_html_email(
        subject=f"A {organization_name} application is waiting for you",
        text_body=text_body,
        html_body=html_body,
        recipients=[parent_email],
        organization=application.organization,
        request=request,
        history_category="application_handoff",
        retain_history_body=False,
    )


def get_primary_parent_email(application: Application) -> Optional[str]:
    """Return the primary parent's email address from Step 7 data.
    Falls back to handoff email, then application email if applicant is a parent.
    """
    if application.profile_workflow_version == 1:
        return _linked_primary_guardian_email(application)

    wizard_data = application.data or {}
    primary_guardian_data = wizard_data.get("step7-primaryparent") or {}
    parent_email = (primary_guardian_data.get("email") or "").strip()
    if parent_email:
        return parent_email

    handoff_email = (wizard_data.get("step7_handoff") or {}).get("parent_email")
    if handoff_email:
        return handoff_email.strip()

    if application.applicant_type == Application.Type.PARENT:
        return (application.email or "").strip() or None

    return None


def document_recipient(application: Application) -> str:
    """Find the parent address eligible for a document challenge."""
    if application.profile_workflow_version == 1:
        return _linked_primary_guardian_email(application) or ""
    if application.applicant_type == Application.Type.PARENT:
        return (application.email or "").strip().lower()
    if application.applicant_type != Application.Type.STUDENT:
        return ""
    wizard_data = application.data
    if not isinstance(wizard_data, dict):
        return ""
    handoff = wizard_data.get("step7_handoff")
    primary = wizard_data.get("step7-primaryparent") or wizard_data.get("step7")
    for record, key in ((handoff, "parent_email"), (primary, "email")):
        if isinstance(record, dict):
            email = record.get(key)
            if isinstance(email, str) and email.strip():
                return email.strip().lower()
    return ""


def _linked_primary_guardian_email(application: Application) -> Optional[str]:
    if not application.primary_guardian_profile_id or not application.organization_id:
        return None
    guardian = Adult.all_objects.filter(
        pk=application.primary_guardian_profile_id,
        organization_id=application.organization_id,
    ).first()
    if guardian is None:
        return None
    return normalize_email(guardian.personal_email or guardian.org_email) or None


def required_application_documents(application: Application):
    """Return the active, tenant-owned required forms for a student application."""
    if application.is_mentor or not application.program_id:
        return ProgramDocument.objects.none()
    return ProgramDocument.objects.filter(
        program_id=application.program_id,
        program__organization_id=application.organization_id,
        is_active=True,
        is_required=True,
    )


def has_required_application_documents(application: Application) -> bool:
    return required_application_documents(application).exists()


def required_application_documents_complete(application: Application) -> bool:
    required_ids = set(
        required_application_documents(application).values_list("pk", flat=True)
    )
    if not required_ids:
        return True
    uploaded_ids = set(
        ApplicationDocumentSubmission.objects.for_organization(application.organization)
        .filter(
            application=application,
            organization_id=application.organization_id,
            document_id__in=required_ids,
            document__program__organization_id=application.organization_id,
        )
        .exclude(file="")
        .values_list("document_id", flat=True)
    )
    return required_ids.issubset(uploaded_ids)


def _collect_applicant_recipients(application: Application) -> List[str]:
    """Return the list of email addresses for the submission-confirmation
    email: the student's email (if any) and the primary parent/guardian's
    email (from Step 6), deduplicated and case-insensitive.

    - Student applicant with their own email: both student + parent.
    - Student applicant who used the parent's email (no student email): just
      that one address (parent took over).
    - Parent applicant: their email plus the student's email if Step 5
      captured one different from the application email.
    """
    wizard_data = application.data or {}
    student_profile_data = wizard_data.get("step5-student")
    if not isinstance(student_profile_data, dict):
        student_profile_data = {}
    primary_guardian_data = wizard_data.get("step7-primaryparent")
    if not isinstance(primary_guardian_data, dict):
        primary_guardian_data = {}

    candidates: List[str] = []
    # Primary applicant email (whoever started / verified the OTP).
    if application.email:
        candidates.append(application.email)
    # Student's email captured on Step 5 (may differ from application.email
    # when a parent applied on behalf of a student who has their own email).
    student_email = (student_profile_data.get("email") or "").strip()
    if student_email:
        candidates.append(student_email)
    # Primary parent / guardian email from Step 7.
    parent_email = (primary_guardian_data.get("email") or "").strip()
    if parent_email:
        candidates.append(parent_email)

    seen = set()
    recipients: List[str] = []
    for addr in candidates:
        key = addr.lower()
        if key and key not in seen:
            seen.add(key)
            recipients.append(addr)
    return recipients


def send_application_submitted_email(application: Application, request=None) -> None:
    """Confirmation email to the applicant on final submission.

    Sent to both the student and the primary parent/guardian (or to just
    the parent if the student doesn't have an email on file).
    """
    recipients = _collect_applicant_recipients(application)
    if not recipients:
        return
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    resume_url = _absolute_apply_url(request, application)
    email_context = _build_application_email_context(
        application,
        {
            "resume_url": resume_url,
        },
    )
    text_body = render_to_string(
        "applications/email/application_submitted.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/application_submitted.html", email_context
    )
    _send_html_email(
        subject=f"Your {organization_name} application has been submitted",
        text_body=text_body,
        html_body=html_body,
        recipients=recipients,
        organization=application.organization,
        request=request,
    )


def send_application_documents_required_email(
    application: Application, request=None
) -> None:
    """Send the required-document link only to the responsible guardian."""
    documents = list(required_application_documents(application))
    if not documents or required_application_documents_complete(application):
        return
    recipient = document_recipient(application)
    if not recipient:
        return
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    documents_url = _application_email_url(
        application,
        reverse(
            "apply_step10_document_access",
            kwargs={"application_id": application.application_id},
        ),
    )
    email_context = _build_application_email_context(
        application,
        {
            "documents": documents,
            "documents_url": documents_url,
        },
    )
    text_body = render_to_string(
        "applications/email/application_documents_required.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/application_documents_required.html", email_context
    )
    _send_html_email(
        subject=f"Action needed: required forms for your {organization_name} application",
        text_body=text_body,
        html_body=html_body,
        recipients=[recipient],
        organization=application.organization,
        request=request,
        history_category="application_document_request",
        retain_history_body=False,
    )


def send_application_approved_email(application: Application, request=None) -> None:
    """Notify the applicant that their application has been approved.

    Student document notices go to the parent responsible for document access.
    """
    if application.is_mentor:
        recipients = _collect_applicant_recipients(application)
    else:
        recipient = document_recipient(application)
        recipients = [recipient] if recipient else []
        if not recipient:
            raise ValueError(
                "A parent or guardian email is required to send the document notice."
            )
    if not recipients:
        return
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    # Link the applicant straight into Step 9 via the resume link, which
    # will redirect to /apply/<id>/step9/ for APPROVED applications.

    documents_url = _absolute_apply_url(request, application)
    has_required_documents = has_required_application_documents(application)
    required_documents_complete = required_application_documents_complete(application)
    email_context = _build_application_email_context(
        application,
        {
            "documents_url": documents_url,
            "has_required_documents": has_required_documents,
            "required_documents_complete": required_documents_complete,
        },
    )
    text_body = render_to_string(
        "applications/email/application_approved.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/application_approved.html", email_context
    )
    if application.is_mentor:
        subject = f"Your {organization_name} application has been approved"
    elif has_required_documents and required_documents_complete:
        subject = f"Approved: your {organization_name} application"
    else:
        subject = (
            f"Approved: action needed to finish your {organization_name} enrollment"
        )
    _send_html_email(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        recipients=recipients,
        organization=application.organization,
        request=request,
    )


def send_application_declined_email(
    application: Application, reason: str = "", request=None
) -> None:
    """Notify the applicant that their application was declined.

    Recipients are the student + primary parent/guardian (or just the
    parent when the student has no email), matching the submission
    confirmation behavior. Called by the lead-mentor review pages when
    an application is marked DECLINED.
    """
    recipients = _collect_applicant_recipients(application)
    if not recipients:
        return
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    email_context = _build_application_email_context(
        application,
        {
            "reason": (reason or "").strip(),
        },
    )
    text_body = render_to_string(
        "applications/email/application_declined.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/application_declined.html", email_context
    )
    _send_html_email(
        subject=f"An update on your {organization_name} application",
        text_body=text_body,
        html_body=html_body,
        recipients=recipients,
        organization=application.organization,
        request=request,
    )


def send_application_converted_email(application: Application, request=None) -> None:
    """Notify the applicant that their application was converted to a student.

    Recipients are the student + primary parent/guardian (or just the
    parent when the student has no email), matching the submission
    confirmation behavior. Called when an application is CONVERTED.
    """
    recipients = _collect_applicant_recipients(application)
    if not recipients:
        return
    organization_name = (
        application.organization.name if application.organization else "Momentum"
    )
    email_context = _build_application_email_context(application)
    text_body = render_to_string(
        "applications/email/application_converted.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/application_converted.html", email_context
    )
    _send_html_email(
        subject=f"Welcome to {organization_name}!",
        text_body=text_body,
        html_body=html_body,
        recipients=recipients,
        organization=application.organization,
        request=request,
    )


class ApplicationConversionError(Exception):
    """Raised when an application cannot be converted to a Student."""


class ApplicationDocumentTransferError(Exception):
    """Raised when an application's signed documents cannot be safely copied."""


def get_locked_application_document_submissions(application, *, using=None):
    """Load and validate every current submission without nullable lock joins."""
    database = using or application._state.db or "default"
    if not application.organization_id:
        raise ApplicationDocumentTransferError(
            "Application documents must belong to this organization and program."
        )

    submissions = list(
        ApplicationDocumentSubmission._base_manager.using(database)
        .filter(application_id=application.pk)
        .order_by("pk")
        .select_for_update()
    )
    documents = list(
        ProgramDocument._base_manager.using(database)
        .filter(pk__in={submission.document_id for submission in submissions})
        .order_by("pk")
        .select_for_update()
    )
    programs = list(
        Program._base_manager.using(database)
        .filter(pk__in={document.program_id for document in documents})
        .order_by("pk")
        .select_for_update()
    )
    document_by_id = {document.pk: document for document in documents}
    program_by_id = {program.pk: program for program in programs}

    if len(document_by_id) != len(
        {submission.document_id for submission in submissions}
    ):
        raise ApplicationDocumentTransferError(
            "Application documents must belong to this organization and program."
        )
    for submission in submissions:
        document = document_by_id.get(submission.document_id)
        program = program_by_id.get(document.program_id) if document else None
        if (
            submission.organization_id != application.organization_id
            or document is None
            or program is None
            or program.organization_id != application.organization_id
            or document.program_id != application.program_id
        ):
            raise ApplicationDocumentTransferError(
                "Application documents must belong to this organization and program."
            )

    return submissions, document_by_id


def transfer_application_documents_to_student(application, student, *, using=None):
    """Copy the application's validated, locked documents to its student."""
    import os

    from django.core.exceptions import SuspiciousFileOperation
    from django.core.files.base import ContentFile

    from programs.models import StudentDocument

    database = using or application._state.db or "default"
    if (
        not application.organization_id
        or student.organization_id != application.organization_id
    ):
        raise ApplicationDocumentTransferError(
            "Application documents must belong to this organization and program."
        )
    submissions, document_by_id = get_locked_application_document_submissions(
        application, using=database
    )

    contents_by_submission = []
    for submission in submissions:
        if not submission.file:
            raise ApplicationDocumentTransferError(
                "A signed document could not be copied to the student profile. "
                "Please check the application document and try again."
            )
        try:
            with submission.file.open("rb") as signed_file:
                contents = signed_file.read()
        except (OSError, SuspiciousFileOperation) as exc:
            raise ApplicationDocumentTransferError(
                "A signed document could not be copied to the student profile. "
                "Please check the application document and try again."
            ) from exc
        contents_by_submission.append((submission, contents))

    for submission, contents in contents_by_submission:
        try:
            student_document, _ = StudentDocument.objects.using(database).get_or_create(
                student=student, program_document=document_by_id[submission.document_id]
            )
            filename = os.path.basename(submission.file.name)
            student_document.file.save(filename, ContentFile(contents), save=True)
        except (OSError, SuspiciousFileOperation) as exc:
            raise ApplicationDocumentTransferError(
                "A signed document could not be copied to the student profile. "
                "Please check the application document and try again."
            ) from exc


def _adult_from_data(parent_data: dict, organization, is_parent: bool = True):
    """Find or create an Adult from a step7-primaryparent/step8-secondaryparent
    (or mentor_info) data dict.

    Match is by email (case-insensitive) when one is provided; otherwise a
    new Adult is created. Existing Adults have their blank/null fields
    filled in from the application data, but non-blank existing values
    are preserved (we trust what's already in the system).
    """
    from programs.models import Adult

    organization_id = getattr(organization, "pk", None)
    if organization_id is None:
        raise ApplicationConversionError(
            "Application has no organization; cannot convert."
        )
    if not parent_data or not isinstance(parent_data, dict):
        return None
    email = (parent_data.get("email") or "").strip()
    legal_first = (
        parent_data.get("legal_first_name") or parent_data.get("first_name") or ""
    ).strip()
    preferred_first = (parent_data.get("preferred_first_name") or "").strip()
    last_name = (parent_data.get("last_name") or "").strip()

    # Organization / institutional identifier -> org_email
    org_account_id = (
        parent_data.get("org_account_id") or parent_data.get("andrew_id") or ""
    ).strip()
    org_email = (
        parent_data.get("org_email")
        or parent_data.get("org_email_fallback")
        or parent_data.get("andrew_email_fallback")
        or ""
    ).strip()
    if org_account_id and not org_email:
        if "@" in org_account_id:
            org_email = org_account_id
        else:
            from organizations.utils import get_organization_setting

            domain = str(
                get_organization_setting(organization, "org_email_domain", "") or ""
            )
            domain = domain.replace(";", ",").split(",")[0].strip().lstrip("@")
            if domain:
                org_email = f"{org_account_id}@{domain}"

    if not email and not org_email and not (legal_first and last_name):
        return None

    adult = None
    if email:
        qs = Adult.objects.for_organization(organization).filter(
            organization_id=organization_id,
            personal_email__iexact=email,
        )
        if legal_first and last_name:
            # Prefer an exact name+email match so that two people sharing
            # the same email (e.g. a mother and father) get separate records.
            exact = qs.filter(
                legal_first_name__iexact=legal_first, last_name__iexact=last_name
            ).first()
            adult = exact if exact is not None else None
        else:
            adult = qs.first()
    if adult is None and org_email:
        adult = (
            Adult.objects.for_organization(organization)
            .filter(organization_id=organization_id, org_email__iexact=org_email)
            .first()
        )

    if adult is None:
        adult = Adult(
            organization=organization,
            legal_first_name=legal_first or "(unknown)",
            last_name=last_name or "(unknown)",
            personal_email=email or None,
            org_email=org_email or None,
        )

    # Fill in any missing fields from the captured data, without
    # overwriting non-blank existing values.
    def _fill_missing_adult_field(field, value):
        value = (value or "").strip() if isinstance(value, str) else value
        if value and not getattr(adult, field, None):
            setattr(adult, field, value)

    _fill_missing_adult_field("legal_first_name", legal_first)
    _fill_missing_adult_field("preferred_first_name", preferred_first)
    _fill_missing_adult_field("last_name", last_name)
    _fill_missing_adult_field("personal_email", email)
    _fill_missing_adult_field("org_email", org_email)
    _fill_missing_adult_field("org_account_id", org_account_id)
    _fill_missing_adult_field("phone_number", parent_data.get("phone_number"))
    _fill_missing_adult_field("phone_type", parent_data.get("phone_type"))
    if parent_data.get("can_receive_texts") and not adult.can_receive_texts:
        adult.can_receive_texts = True
    _fill_missing_adult_field("address", parent_data.get("address"))
    _fill_missing_adult_field("city", parent_data.get("city"))
    _fill_missing_adult_field("state", parent_data.get("state"))
    _fill_missing_adult_field("zip_code", parent_data.get("zip_code"))
    _fill_missing_adult_field("pronouns", parent_data.get("pronouns"))
    _fill_missing_adult_field("discord_username", parent_data.get("discord_username"))
    _fill_missing_adult_field("employer", parent_data.get("employer"))
    _fill_missing_adult_field("notes", parent_data.get("notes"))

    # For boolean fields, only update if the existing value is False and we have a True value.
    if parent_data.get("email_updates") and not adult.email_updates:
        adult.email_updates = True

    # Only set the parent flag when the applicant is a parent; never clear it
    # on a matched record (e.g. an existing parent also applying as a mentor).
    if is_parent:
        adult.is_parent = True
    adult.save()
    return adult


def _student_from_application(application: Application):
    """Find or create a Student from the application's step5 + email data.

    - If the wizard captured an `_existing_student_id`, that record is used.
    - Otherwise looks up by `personal_email`/`andrew_email` matching the
      application's email or step5 personal email.
    - Falls back to creating a new Student from the step5 form fields.
    """
    from programs.models import NCESSchool, School, Student

    organization = application.organization
    organization_id = application.organization_id
    if organization_id is None:
        raise ApplicationConversionError(
            "Application has no organization; cannot convert."
        )

    # Surface legacy step keys (e.g. ``step5`` → ``step5-student``) so legacy
    # applications convert; callers that care about the persist side-effect
    # run ``normalize_step_data(save=True)`` first.
    application.normalize_step_data(save=False)
    wizard_data = application.data or {}
    step5_raw = normalize_step_keys(wizard_data).get("step5-student")
    if not isinstance(step5_raw, dict):
        step5_raw = {}
    step5 = step5_raw.copy()
    existing_id = step5.pop("_existing_student_id", None)

    student = None
    if existing_id:
        student = Student.objects.filter(pk=existing_id).first()
        if student and student.organization_id != organization_id:
            raise ApplicationConversionError(
                "The selected student does not belong to this organization."
            )

    students = Student.objects.for_organization(organization).filter(
        organization_id=organization_id
    )

    candidate_emails = [
        (application.email or "").strip(),
        (step5.get("personal_email") or "").strip(),
    ]
    candidate_emails = [e for e in candidate_emails if e]
    if student is None and candidate_emails:
        candidate_email_query = Q()
        for e in candidate_emails:
            candidate_email_query |= Q(personal_email__iexact=e) | Q(
                org_email__iexact=e
            )
        student = students.filter(candidate_email_query).first()

    if student is None:
        legal_first = (step5.get("legal_first_name") or "").strip()
        last_name = (step5.get("last_name") or "").strip()
        if not legal_first or not last_name:
            raise ApplicationConversionError(
                "Cannot create a Student: legal first name and last name "
                "are required in the application data (step 5)."
            )
        dob = step5.get("date_of_birth")
        if not dob:
            raise ApplicationConversionError(
                "Cannot create a Student: date of birth is required in the "
                "application data (step 5)."
            )
        # Try a case-insensitive name + DOB match before creating a new record.
        # This prevents duplicates when the same student re-applies with a
        # differently-cased name (e.g. "SMITH" vs "Smith") or a different email.
        student = students.filter(
            legal_first_name__iexact=legal_first,
            last_name__iexact=last_name,
            date_of_birth=dob,
        ).first()

    if student is None:
        legal_first = (step5.get("legal_first_name") or "").strip()
        last_name = (step5.get("last_name") or "").strip()
        dob = step5.get("date_of_birth")
        student = Student(
            organization=organization,
            legal_first_name=legal_first,
            last_name=last_name,
            date_of_birth=dob,
        )

    # Apply / fill from step5 without overwriting non-blank existing values.
    def _fill_missing_student_field(field, value):
        value = (value or "").strip() if isinstance(value, str) else value
        if value and not getattr(student, field, None):
            setattr(student, field, value)

    _fill_missing_student_field("legal_first_name", step5.get("legal_first_name"))
    _fill_missing_student_field(
        "preferred_first_name",
        step5.get("preferred_first_name") or step5.get("first_name"),
    )
    _fill_missing_student_field("last_name", step5.get("last_name"))
    _fill_missing_student_field("pronouns", step5.get("pronouns"))
    if step5.get("date_of_birth") and not student.date_of_birth:
        student.date_of_birth = step5["date_of_birth"]

    # Use verified application email as fallback for personal_email if not provided in step 5
    personal_email = step5.get("personal_email")
    if not personal_email and application.applicant_type == Application.Type.STUDENT:
        personal_email = application.email
    _fill_missing_student_field("personal_email", personal_email)

    if "directory_consent" in step5:
        student.directory_consent = bool(step5["directory_consent"])
    _fill_missing_student_field("phone_number", step5.get("phone_number"))
    _fill_missing_student_field("phone_type", step5.get("phone_type"))
    if "can_receive_texts" in step5:
        student.can_receive_texts = bool(step5["can_receive_texts"])
    _fill_missing_student_field("address", step5.get("address"))
    _fill_missing_student_field("city", step5.get("city"))
    _fill_missing_student_field("state", step5.get("state"))
    _fill_missing_student_field("zip_code", step5.get("zip_code"))
    if step5.get("graduation_year") and not student.graduation_year:
        try:
            student.graduation_year = int(step5["graduation_year"])
        except (TypeError, ValueError):
            pass
    _fill_missing_student_field("tshirt_size", step5.get("tshirt_size"))
    _fill_missing_student_field("allergies", step5.get("allergies"))
    _fill_missing_student_field(
        "dietary_restrictions", step5.get("dietary_restrictions")
    )
    _fill_missing_student_field("medical_notes", step5.get("medical_notes"))

    # Experience / qualitative questions (from step6)
    step6 = wizard_data.get("step6-experience")
    if not isinstance(step6, dict):
        step6 = {}
    _fill_missing_student_field("interest_reason", step6.get("interest_reason"))
    _fill_missing_student_field("hoped_gains", step6.get("hoped_gains"))
    _fill_missing_student_field(
        "prior_robotics_experience", step6.get("prior_robotics_experience")
    )
    _fill_missing_student_field("referral_source", step6.get("referral_source"))

    # Legacy JSON-payload conversion path. Older wizard data stored school
    # names, while current submissions store the selected NCES ID plus any
    # explicit unlisted text.
    from .forms import HOMESCHOOLED, NOT_LISTED_SCHOOL

    school_name = (step5.get("school_name") or "").strip()
    school_name_other = (step5.get("school_name_other") or "").strip()
    school_answered = bool(
        step5.get("school_nces_id")
        or step5.get("school_name_other")
        or step5.get("_school_not_listed")
        or step5.get("is_homeschooled")
        or school_name
    )
    school_value = str(
        step5.get("school_catalog_id") or step5.get("school_nces_id") or school_name
    ).strip()
    if school_answered:
        if step5.get("is_homeschooled") or school_name == HOMESCHOOLED:
            student.is_homeschooled = True
            student.nces_school = None
            student.school = None
            student.school_name_other = None
        elif step5.get("_school_not_listed") or school_name == NOT_LISTED_SCHOOL:
            student.is_homeschooled = False
            student.nces_school = None
            student.school = None
            student.school_name_other = school_name_other or None
        else:
            nces_school = NCESSchool.objects.filter(pk=school_value).first()
            if nces_school is not None:
                student.is_homeschooled = False
                student.nces_school = nces_school
                student.school = None
                student.school_name_other = None
            elif school_value:
                student.is_homeschooled = False
                # Preserve old wizard selections by linking a legacy school
                # that already exists; otherwise keep the name as free text.
                school = School.objects.filter(
                    organization=organization, name=school_value
                ).first()
                student.nces_school = None
                if school is not None:
                    student.school = school
                    student.school_name_other = None
                else:
                    student.school = None
                    student.school_name_other = school_value

    if student.organization_id != organization_id:
        raise ApplicationConversionError(
            "The selected student does not belong to this organization."
        )
    student.save()

    # M2M Race ethnicities (only if student didn't already have some on file)
    race_ids = step5.get("race_ethnicities")
    if (
        race_ids
        and isinstance(race_ids, (list, tuple, set))
        and not student.race_ethnicities.exists()
    ):
        student.race_ethnicities.set(race_ids)

    return student


def convert_application_to_student(application: Application, request=None):
    """Convert an APPROVED_SIGNED application into a real Student record.

    Creates / updates Student + Adult records, links primary/secondary
    contacts, creates an Enrollment in the application's program, and
    flips the application status to CONVERTED. Idempotent: if the
    application has already been converted, returns the existing
    student.
    """

    from programs.models import Enrollment

    organization_id = application.organization_id
    if organization_id is None:
        raise ApplicationConversionError(
            "Application has no organization; cannot convert."
        )
    organization = application.organization
    if (
        application.program_id
        and application.program.organization_id != organization_id
    ):
        raise ApplicationConversionError(
            "Application program does not belong to this organization."
        )

    if application.converted_student_id:
        if application.converted_student.organization_id != organization_id:
            raise ApplicationConversionError(
                "Converted student does not belong to this organization."
            )
        return application.converted_student

    if application.converted_mentor_adult_id:
        if application.converted_mentor_adult.organization_id != organization_id:
            raise ApplicationConversionError(
                "Converted mentor does not belong to this organization."
            )
        return application.converted_mentor_adult

    # Mentors don't produce a Student record, so idempotency is tracked by
    # the CONVERTED status plus a lookup of the created mentor Adult.
    if (
        application.applicant_type == Application.Type.MENTOR
        and application.status == Application.Status.CONVERTED
    ):
        application.normalize_step_data(save=True)
        return find_existing_mentor_by_email(
            application.email, organization=application.organization
        )

    if application.status not in (
        Application.Status.APPROVED,
        Application.Status.APPROVED_SIGNED,
    ):
        raise ApplicationConversionError("Only approved applications can be converted.")
    # If approved (not yet APPROVED_SIGNED), verify there are no
    # required signed documents still missing for the program.
    if application.status == Application.Status.APPROVED and application.program_id:
        from programs.models import ProgramDocument

        required_docs = ProgramDocument.objects.filter(
            program_id=application.program_id, is_active=True, is_required=True
        )
        submitted_ids = set(
            application.document_submissions.values_list("document_id", flat=True)
        )
        missing = [d for d in required_docs if d.id not in submitted_ids]
        if missing:
            names = ", ".join(d.name for d in missing)
            raise ApplicationConversionError(
                "Cannot convert: required signed documents are still "
                f"missing: {names}."
            )
    # Mentors apply to the organization, not a program, so they are the one
    # applicant type that converts without a program selected.
    if (
        not application.program_id
        and application.applicant_type != Application.Type.MENTOR
    ):
        raise ApplicationConversionError(
            "Application has no program selected; cannot enroll."
        )

    with transaction.atomic():
        current = Application.objects.select_for_update().get(
            pk=application.pk, organization_id=organization_id
        )
        application = current
        answers = []
        if application.applicant_type != Application.Type.MENTOR:
            from .answers import extract_experience_answers

            try:
                answers = extract_experience_answers(application.data)
            except ValueError as exc:
                raise ApplicationConversionError(str(exc)) from exc
        application.normalize_step_data(save=True)
        wizard_data = application.data or {}
        if application.applicant_type == Application.Type.MENTOR:
            mentor_data = (wizard_data.get("mentor_info") or {}).copy()
            # Ensure the verified email is used as personal_email if none provided in the form
            if not mentor_data.get("email"):
                mentor_data["email"] = application.email

            # If the verified email belongs to this organization, retain it as
            # the organization email fallback.
            if organization.is_org_email(application.email):
                mentor_data["org_email_fallback"] = application.email

            adult = _adult_from_data(
                mentor_data, organization=organization, is_parent=False
            )
            adult.is_mentor = True
            adult.save()

            application.status = Application.Status.CONVERTED
            application.converted_at = timezone.now()
            application.converted_mentor_adult = adult
            application.save(
                update_fields=[
                    "status",
                    "converted_at",
                    "converted_mentor_adult",
                    "updated_at",
                ]
            )

            log_event(
                request=request,
                event=AuditEvent.ACCOUNT_CREATED,
                resource=adult,
                notes=f"Mentor account provisioned via application conversion ({application.application_id}).",
            )
            return adult

        primary = _adult_from_data(
            wizard_data.get("step7-primaryparent") or {}, organization=organization
        )
        secondary = _adult_from_data(
            wizard_data.get("step8-secondaryparent") or {}, organization=organization
        )

        student = _student_from_application(application)

        for contact_id in (student.primary_contact_id, student.secondary_contact_id):
            if (
                contact_id
                and not Adult.objects.filter(
                    pk=contact_id, organization_id=organization_id
                ).exists()
            ):
                raise ApplicationConversionError(
                    "Student contacts must belong to this organization."
                )

        # Link contacts if not already set on the student.
        changed = False
        if primary and not student.primary_contact_id:
            student.primary_contact = primary
            changed = True
        if secondary and not student.secondary_contact_id:
            student.secondary_contact = secondary
            changed = True
        if changed:
            student.save()

        # Ensure bi-directional M2M relationship is also established with correct relationship type.
        from programs.models import AdultStudentRelationship

        def link_guardian(adult, guardian_data):
            if adult.organization_id != organization_id:
                raise ApplicationConversionError(
                    "Student contacts must belong to this organization."
                )
            if (
                AdultStudentRelationship.objects.filter(adult=adult, student=student)
                .exclude(organization_id=organization_id)
                .exists()
            ):
                raise ApplicationConversionError(
                    "Existing student contact relationship requires review."
                )
            return AdultStudentRelationship.objects.update_or_create(
                organization_id=organization_id,
                adult=adult,
                student=student,
                defaults={
                    "relationship_to_student": (
                        guardian_data.get("relationship_to_student") or "parent"
                    )[:20],
                    "specific_relationship": (
                        guardian_data.get("specific_relationship") or ""
                    )[:100],
                },
            )

        if primary:
            guardian_data = wizard_data.get("step7-primaryparent") or {}
            _, created = link_guardian(primary, guardian_data)
            if created:
                log_event(
                    request=request,
                    event=AuditEvent.GUARDIAN_ADDED,
                    resource=student,
                    after={
                        "guardian": str(primary),
                        "relationship": guardian_data.get("relationship_to_student"),
                    },
                    notes="Primary guardian added via application conversion.",
                )

        if secondary:
            guardian_data = wizard_data.get("step8-secondaryparent") or {}
            _, created = link_guardian(secondary, guardian_data)
            if created:
                log_event(
                    request=request,
                    event=AuditEvent.GUARDIAN_ADDED,
                    resource=student,
                    after={
                        "guardian": str(secondary),
                        "relationship": guardian_data.get("relationship_to_student"),
                    },
                    notes="Secondary guardian added via application conversion.",
                )

        if (
            Enrollment.objects.filter(student=student, program=application.program)
            .exclude(organization_id=organization_id)
            .exists()
        ):
            raise ApplicationConversionError(
                "Existing enrollment requires organization review."
            )
        Enrollment.objects.get_or_create(
            organization_id=organization_id,
            student=student,
            program=application.program,
        )

        try:
            transfer_application_documents_to_student(
                application, student, using=application._state.db
            )
        except ApplicationDocumentTransferError as exc:
            raise ApplicationConversionError(str(exc)) from exc

        log_event(
            request=request,
            event=AuditEvent.ENROLLMENT_CHANGED,
            resource=student,
            after={"program": application.program.name},
            notes=f"Student enrolled via application conversion ({application.application_id}).",
        )

        application.converted_student = student
        application.converted_at = timezone.now()
        application.status = Application.Status.CONVERTED
        application.save(
            update_fields=[
                "converted_student",
                "converted_at",
                "status",
                "updated_at",
            ]
        )
        from .answers import save_experience_answers

        save_experience_answers(application, student, answers)

    # Send notification email outside the transaction
    send_application_converted_email(application, request=request)

    return student


def send_lead_notification_email(application: Application, request=None) -> None:
    """Notify lead mentors that a new application was submitted."""
    if not application.organization_id:
        return

    recipients = sorted(
        get_local_lead_mentor_notification_emails(application.organization)
    )
    if not recipients:
        return
    email_context = _build_application_email_context(
        application,
        {
            "applicant_data": application.data or {},
        },
    )
    text_body = render_to_string(
        "applications/email/lead_notification.txt", email_context
    )
    html_body = render_to_string(
        "applications/email/lead_notification.html", email_context
    )
    _send_html_email(
        subject=f"New application: {application.application_id}",
        text_body=text_body,
        html_body=html_body,
        recipients=recipients,
        organization=application.organization,
        request=request,
    )
