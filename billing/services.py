"""Record and summarize the students counted for each organization per month."""

from django.db import DEFAULT_DB_ALIAS
from django.db.models import Count, Q

from organizations.utils import get_organization_localdate
from programs.models import Enrollment

from .models import StudentMonthCount


def current_month(organization):
    return get_organization_localdate(organization).replace(day=1)


def is_running(today, graduated, program_active, start, end):
    """Whether an active enrollment meets the running-program counting rule."""
    return bool(
        not graduated
        and program_active
        and (start is None or start <= today)
        and (end is None or end >= today)
    )


def record_student_counts(
    organization, *, enrollment_pk=None, dry_run=False, using=DEFAULT_DB_ALIAS
):
    """Count students with an active enrollment for the current month.

    Safe to repeat: rows are only added, or upgraded to ``in_running_program``.
    Returns ``(added, upgraded)``.
    """
    today = get_organization_localdate(organization)
    month = today.replace(day=1)
    enrollments = (
        Enrollment.objects.using(using)
        .for_organization(organization)
        .filter(
            active=True,
            student__organization=organization,
            program__organization=organization,
        )
    )
    if enrollment_pk is not None:
        enrollments = enrollments.filter(pk=enrollment_pk)

    students = {}
    for student_id, graduated, program_active, start, end in enrollments.values_list(
        "student_id",
        "student__graduated",
        "program__active",
        "program__start_date",
        "program__end_date",
    ):
        running = is_running(today, graduated, program_active, start, end)
        students[student_id] = students.get(student_id, False) or running
    if not students:
        return 0, 0

    rows = (
        StudentMonthCount.objects.using(using)
        .for_organization(organization)
        .filter(month=month)
    )
    existing = dict(
        rows.filter(student_id__in=students).values_list(
            "student_id", "in_running_program"
        )
    )
    new = [
        StudentMonthCount(
            organization=organization,
            month=month,
            student_id=student_id,
            in_running_program=running,
        )
        for student_id, running in students.items()
        if student_id not in existing
    ]
    upgrades = [
        student_id
        for student_id, counted_running in existing.items()
        if students[student_id] and not counted_running
    ]
    if not dry_run:
        if new:
            StudentMonthCount.objects.using(using).bulk_create(
                new, ignore_conflicts=True
            )
        if upgrades:
            rows.filter(student_id__in=upgrades).update(in_running_program=True)
    return len(new), len(upgrades)


def merge_student_counts(keep, source):
    """Avoid counting merged duplicates twice in the current month.

    Earlier months are left as they were recorded.
    """
    organization = keep.organization
    rows = StudentMonthCount.objects.for_organization(organization).filter(
        month=current_month(organization)
    )
    source_row = rows.filter(student_id=source.pk).first()
    if source_row is None:
        return
    keep_row = rows.filter(student_id=keep.pk).first()
    if keep_row is None:
        source_row.student_id = keep.pk
        source_row.save(update_fields=["student_id"])
        return
    keep_row.in_running_program |= source_row.in_running_program
    keep_row.first_counted_at = min(
        keep_row.first_counted_at, source_row.first_counted_at
    )
    keep_row.save(update_fields=["in_running_program", "first_counted_at"])
    source_row.delete()


def monthly_count_summary(organization, limit=12):
    """Return the most recent months, newest first, including the current one."""
    summary = list(
        StudentMonthCount.objects.for_organization(organization)
        .values("month")
        .annotate(
            total=Count("id"),
            running=Count("id", filter=Q(in_running_program=True)),
        )
        .order_by("-month")[:limit]
    )
    month = current_month(organization)
    if not summary or summary[0]["month"] != month:
        summary.insert(0, {"month": month, "total": 0, "running": 0})
    return summary[:limit]
