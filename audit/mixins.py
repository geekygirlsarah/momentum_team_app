from contextlib import suppress

from audit.events import AuditEvent
from audit.service import log_deletion, log_event
from programs.permission_views import get_user_role


def _build_student_scope_notes(user, student):
    """Build program-scope context for SENSITIVE_DATA_VIEW audit notes.

    Uses prefetched data where available to avoid extra queries.
    """
    from programs.models import Student

    if not isinstance(student, Student):
        return ""

    student_programs = sorted(
        {
            enrollment.program.name
            for enrollment in student.enrollment_set.all()
            if (
                getattr(enrollment, "active", True)
                and enrollment.program_id
                and enrollment.program
            )
        }
    )
    if not student_programs:
        return ""

    # Find the actor's Adult record to get their program affiliations
    adult = getattr(user, "adult_profile", None)
    if not adult:
        return ""

    from programs.models import AdultStudentRelationship

    actor_programs = sorted(
        set(
            AdultStudentRelationship.objects.filter(
                adult=adult,
                student__enrollment__active=True,
            ).values_list("student__enrollment__program__name", flat=True)
        )
    )

    if not actor_programs:
        scope = "no-match"
    elif set(student_programs) <= set(actor_programs):
        scope = "full-match"
    else:
        scope = "partial-match"

    return (
        f" Student programs: [{', '.join(student_programs)}]."
        f" Actor programs: [{', '.join(actor_programs)}]."
        f" SCOPE: {scope}"
    )


class SensitiveDataViewMixin:
    """
    Mixin to log when sensitive data is viewed by a mentor.
    Should be added to DetailViews or UpdateViews of sensitive models (Student, Adult).
    """

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)

        # We only log if the user is a mentor (including lead mentors)
        organization = getattr(request, "organization", None)
        role = get_user_role(request.user, org=organization)
        if role in ["Mentor", "LeadMentor"]:
            # The object being viewed
            obj = getattr(self, "object", None)
            if not obj and hasattr(self, "get_object"):
                with suppress(Exception):
                    obj = self.get_object()

            if obj:
                scope_notes = _build_student_scope_notes(request.user, obj)
                audit_entry = log_event(
                    event=AuditEvent.SENSITIVE_DATA_VIEW,
                    resource=obj,
                    request=request,
                    notes=(
                        f"Mentor {request.user.email} viewed "
                        f"{type(obj).__name__} data.{scope_notes}"
                    ),
                )
                from programs.models import Student

                if audit_entry and isinstance(obj, Student):
                    from audit.profile_alerts import check_profile_access_anomaly

                    check_profile_access_anomaly(
                        request.user, organization, request=request
                    )

        return response


class AuditedDeleteMixin:
    """Write a RECORD_DELETED audit entry before a generic DeleteView deletes.

    Mix this in ahead of ``DeleteView`` in the MRO. The entry is written in
    ``form_valid`` *before* delegating to ``super()`` (which performs the delete),
    so the object is still live when its snapshot is captured.

    Subclasses may override :meth:`audit_snapshot` to record the fields that
    matter for their model, or set ``audit_notes`` for a custom message.
    """

    audit_notes: str = ""

    def audit_snapshot(self, obj) -> dict | None:
        """Return a small ``before`` dict for the audit entry (default: None)."""
        return None

    def form_valid(self, form):
        obj = getattr(self, "object", None) or self.get_object()
        log_deletion(
            resource=obj,
            request=self.request,
            before=self.audit_snapshot(obj),
            notes=self.audit_notes or f"{type(obj).__name__} deleted: {obj}",
        )
        return super().form_valid(form)
