"""Shared helpers for computing outreach stats and check-in access."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from outreach.models import OutreachSignup

#: After a shift ends, its champion may keep operating the check-in/out page
#: for this long so stragglers can be tapped out. Mentors can always edit.
CHECKIN_GRACE_HOURS = 4
CHECKIN_GRACE = timedelta(hours=CHECKIN_GRACE_HOURS)


def shift_end_datetime(shift):
    """Aware datetime for when ``shift`` is scheduled to end."""
    end_dt = datetime.combine(shift.date, shift.end_time)
    if timezone.is_naive(end_dt):
        end_dt = timezone.make_aware(end_dt)
    return end_dt


def _scheduled_shift_interval(shift):
    start = datetime.combine(shift.date, shift.start_time)
    end = datetime.combine(shift.date, shift.end_time)
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    if timezone.is_naive(end):
        end = timezone.make_aware(end)
    return start, end


def compute_outreach_stats(signups):
    """Compute career-to-date outreach stats from a list/queryset of ``OutreachSignup``.

    Completed hours come from the *actual* attended time on past shifts that
    have been finalized via check-in/check-out. Pending hours are the
    scheduled hours of upcoming shifts plus shifts that are over but haven't
    had attendance recorded yet (so a student can't bank hours for a past
    event nobody stamped). Overlapping intervals are counted once, with
    completed attendance taking precedence over pending scheduled time.
    """
    championed_event_ids = set()
    completed_intervals = []
    pending_intervals = []
    unconfirmed_count = 0

    for signup in signups:
        if signup.role == OutreachSignup.CHAMPION:
            championed_event_ids.add(signup.shift.event_id)
        if signup.shift.is_past and signup.is_finalized:
            if signup.attended_hours:
                completed_intervals.append(
                    (signup.checked_in_at, signup.checked_out_at)
                )
            else:
                completed_intervals.append(_scheduled_shift_interval(signup.shift))
        else:
            pending_intervals.append(_scheduled_shift_interval(signup.shift))
            if signup.shift.is_past:
                unconfirmed_count += 1

    completed_intervals = _merge_intervals(completed_intervals)
    all_intervals = _merge_intervals(completed_intervals + pending_intervals)
    completed_hours = (
        sum((end - start).total_seconds() for start, end in completed_intervals)
        / 3600.0
    )
    total_unique_hours = (
        sum((end - start).total_seconds() for start, end in all_intervals) / 3600.0
    )
    pending_hours = total_unique_hours - completed_hours

    return {
        "championed_count": len(championed_event_ids),
        "total_outreach_hours": completed_hours,
        "pending_outreach_hours": pending_hours,
        "unconfirmed_count": unconfirmed_count,
    }


def _merge_intervals(
    intervals: Iterable[tuple[datetime | None, datetime | None]],
) -> list[tuple[datetime, datetime]]:
    valid_intervals: list[tuple[datetime, datetime]] = []
    for start, end in intervals:
        if start is None or end is None or end <= start:
            continue
        valid_intervals.append((start, end))
    valid_intervals.sort()
    merged: list[tuple[datetime, datetime]] = []
    for start, end in valid_intervals:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def compute_attendance_overlap_hours(signups, attendance_sessions, now=None):
    """Return finalized outreach time that overlaps kiosk attendance time.

    Overlapping intervals on either side are merged before calculating the
    intersection, so the same elapsed time is only counted once. Open kiosk
    sessions are treated as ending at ``now`` (or the current time).
    """
    now = now or timezone.now()
    outreach_intervals = _merge_intervals(
        (signup.checked_in_at, signup.checked_out_at)
        for signup in signups
        if signup.is_finalized
    )
    attendance_intervals = _merge_intervals(
        (session.check_in, session.check_out or now) for session in attendance_sessions
    )

    outreach_index = 0
    attendance_index = 0
    overlap_seconds = 0
    while outreach_index < len(outreach_intervals) and attendance_index < len(
        attendance_intervals
    ):
        outreach_start, outreach_end = outreach_intervals[outreach_index]
        attendance_start, attendance_end = attendance_intervals[attendance_index]
        overlap = min(outreach_end, attendance_end) - max(
            outreach_start, attendance_start
        )
        overlap_seconds += max(0, overlap.total_seconds())

        if outreach_end <= attendance_end:
            outreach_index += 1
        if attendance_end <= outreach_end:
            attendance_index += 1

    return overlap_seconds / 3600.0


def get_attendance_overlap_hours_by_student(
    student_ids, program, organization, signups_by_student=None, now=None
):
    """Return career-to-date outreach/attendance overlap for selected students.

    Attendance timestamps are loaded in one organization-scoped query and
    restricted to the finalized outreach time range. Closed-session results
    are cached by a fingerprint of the signup and attendance intervals, so
    direct or bulk edits naturally select a new cache entry. Open attendance
    sessions are recalculated on every request because their end time changes.
    """
    from attendance.models import AttendanceSession

    organization = organization or getattr(program, "organization", None)
    student_ids = sorted(set(student_ids))
    if not student_ids:
        return {}
    if organization is None or program.organization_id != organization.pk:
        return {student_id: 0.0 for student_id in student_ids}

    signups_by_student = signups_by_student or defaultdict(list)
    if not signups_by_student:
        signups = (
            OutreachSignup.objects.for_organization(organization)
            .filter(
                organization=organization,
                student_id__in=student_ids,
                student__organization=organization,
                shift__organization=organization,
                shift__event__organization=organization,
                shift__event__program=program,
            )
            .select_related("shift", "shift__event")
        )
        for signup in signups:
            signups_by_student[signup.student_id].append(signup)

    scoped_signups = defaultdict(list)
    for student_id in student_ids:
        for signup in signups_by_student.get(student_id, ()):
            if (
                signup.organization_id == organization.pk
                and signup.student_id == student_id
                and signup.shift.organization_id == organization.pk
                and signup.shift.event.organization_id == organization.pk
                and signup.shift.event.program_id == program.pk
            ):
                scoped_signups[student_id].append(signup)

    def timestamp(value):
        return value.isoformat() if value else None

    finalized_signups = {}
    signup_fingerprints = {}
    interval_bounds = []
    for student_id in student_ids:
        student_signups = scoped_signups[student_id]
        signup_fingerprints[student_id] = sorted(
            (
                signup.pk,
                timestamp(signup.checked_in_at),
                timestamp(signup.checked_out_at),
                bool(signup.is_finalized),
            )
            for signup in student_signups
        )
        finalized = [
            signup
            for signup in student_signups
            if signup.is_finalized
            and signup.checked_in_at
            and signup.checked_out_at
            and signup.checked_out_at > signup.checked_in_at
        ]
        finalized_signups[student_id] = finalized
        interval_bounds.extend(
            (signup.checked_in_at, signup.checked_out_at) for signup in finalized
        )

    results = {student_id: 0.0 for student_id in student_ids}
    if not interval_bounds:
        return results

    window_start = min(start for start, _ in interval_bounds)
    window_end = max(end for _, end in interval_bounds)
    attendance_by_student = defaultdict(list)
    attendance_sessions = (
        AttendanceSession.objects.for_organization(organization)
        .filter(
            student_id__in=[
                student_id
                for student_id, signups in finalized_signups.items()
                if signups
            ],
            student__organization=organization,
            program__organization=organization,
            check_in__lt=window_end,
        )
        .filter(Q(check_out__isnull=True) | Q(check_out__gt=window_start))
        .only("student_id", "check_in", "check_out")
    )
    for session in attendance_sessions:
        attendance_by_student[session.student_id].append(session)

    missing = object()
    for student_id, signups in finalized_signups.items():
        if not signups:
            continue
        student_sessions = attendance_by_student[student_id]
        payload = json.dumps(
            {
                "signups": signup_fingerprints[student_id],
                "attendance": sorted(
                    (
                        timestamp(session.check_in) or "",
                        timestamp(session.check_out) or "",
                    )
                    for session in student_sessions
                ),
            },
            separators=(",", ":"),
        )
        fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        key = (
            f"outreach-attendance-overlap:v1:{organization.pk}:"
            f"{program.pk}:{student_id}:{fingerprint}"
        )
        cached_value = cache.get(key, missing)
        if cached_value is not missing:
            results[student_id] = cached_value
            continue

        overlap_hours = compute_attendance_overlap_hours(
            signups, student_sessions, now=now
        )
        results[student_id] = overlap_hours
        if not any(session.check_out is None for session in student_sessions):
            cache.set(key, overlap_hours, timeout=60 * 60 * 24)

    return results


def get_student_outreach_stats(student, program):
    """Return career-to-date outreach stats for ``student`` within ``program``.

    See ``compute_outreach_stats`` for the keys returned.
    """
    signups = OutreachSignup.objects.filter(
        student=student, shift__event__program=program
    ).select_related("shift", "shift__event")
    return compute_outreach_stats(signups)


def get_outreach_stats_by_student(student_ids, program, organization):
    """Return scoped career-to-date outreach statistics for selected students."""
    student_ids = list(dict.fromkeys(student_ids))
    if not student_ids:
        return {}

    results = {
        student_id: {
            "championed_count": 0,
            "total_outreach_hours": 0.0,
            "pending_outreach_hours": 0.0,
            "unconfirmed_count": 0,
            "shifts_attended": 0,
            "shifts_signed_up": 0,
        }
        for student_id in student_ids
    }
    if (
        organization is None
        or program is None
        or program.organization_id != getattr(organization, "pk", organization)
    ):
        return results

    signups_by_student = defaultdict(list)
    signups = (
        OutreachSignup.objects.for_organization(organization)
        .filter(
            organization=organization,
            student_id__in=student_ids,
            student__organization=organization,
            shift__organization=organization,
            shift__event__organization=organization,
            shift__event__program=program,
            shift__event__program__organization=organization,
        )
        .select_related("shift", "shift__event")
    )
    for signup in signups:
        signups_by_student[signup.student_id].append(signup)

    for student_id, student_signups in signups_by_student.items():
        stats = compute_outreach_stats(student_signups)
        results[student_id] = {
            **stats,
            "shifts_attended": sum(
                1 for signup in student_signups if signup.is_finalized
            ),
            "shifts_signed_up": len(student_signups),
        }
    return results


def can_view_checkin(user, shift, organization=None):
    """Who may open (even read-only) the check-in page for ``shift``.

    Mentors/Lead Mentors always; a student only if they champion the shift.
    """
    from programs.permission_views import can_user_write, user_is_mentor_or_lead

    organization = (
        organization
        or getattr(shift, "organization", None)
        or shift.event.program.organization
    )
    if user_is_mentor_or_lead(user, org=organization):
        return True
    return can_user_write(user, "outreach", shift, org=organization)


def can_operate_checkin(user, shift, organization=None):
    """Who may tap students in/out on the check-in page for ``shift``.

    Mentors/Lead Mentors always. A shift's champion may operate it until
    *every* signup has both a check-in and check-out, or until the grace
    window after the shift ends — whichever comes first.
    """
    from programs.permission_views import can_user_write, user_is_mentor_or_lead

    organization = (
        organization
        or getattr(shift, "organization", None)
        or shift.event.program.organization
    )
    if user_is_mentor_or_lead(user, org=organization):
        return True
    if not can_user_write(user, "outreach", shift, org=organization):
        return False
    if timezone.now() > shift_end_datetime(shift) + CHECKIN_GRACE:
        return False
    signups = list(shift.signups.all())
    if signups and all(s.checked_in_at and s.checked_out_at for s in signups):
        return False
    return True
