"""Weekly digest service for students, parents, and mentors."""

import datetime
import logging
from decimal import Decimal
from typing import Any, Dict, List, Optional

from django.db.models import F, Prefetch, Q, Sum
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceSession
from organizations.models import Organization
from organizations.utils import (
    get_organization_localdate,
    get_organization_timezone,
    get_organization_timezone_name,
)
from outreach.models import (
    OutreachMentorSignup,
    OutreachShift,
    OutreachSignup,
)
from outreach.utils import compute_outreach_stats
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    Student,
)
from programs.utils import (
    active_mentors,
    active_students,
)
from programs.utils.balances import (
    InconsistentBalanceStatementError,
    TenantBalanceStatementCalculator,
)
from programs.utils.contact_email import profile_contact_email

logger = logging.getLogger(__name__)


def get_upcoming_calendar_events(
    organization: Optional[Organization],
    user=None,
    role: str = "Student",
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
) -> List[Dict[str, Any]]:
    """Retrieve upcoming events visible to the user.

    Userless recipients can see public feeds only.
    """
    if not isinstance(organization, Organization) or organization.pk is None:
        return []

    organization_timezone = get_organization_timezone(organization)
    ref_date = reference_date or get_organization_localdate(organization)
    end_date = ref_date + datetime.timedelta(days=days_ahead)
    query_start_date = ref_date - datetime.timedelta(days=1)
    query_end_date = end_date + datetime.timedelta(days=1)
    events = []

    try:
        from calendar_feeds.models import CalendarFeed

        feeds = (
            CalendarFeed.objects.for_organization(organization)
            .filter(organization=organization, is_active=True)
            .exclude(
                source_type__in=[
                    CalendarFeed.SOURCE_OUTREACH,
                    CalendarFeed.SOURCE_TRAVEL,
                ]
            )
        )

        for feed in feeds:
            if feed.has_foreign_owned_children():
                continue

            can_read = False
            if user and user.is_authenticated:
                can_read = feed.user_can_read(user)
            else:
                if feed.is_public:
                    can_read = True

            if can_read:
                feed_events = feed.get_events_for_date_range(
                    query_start_date, query_end_date
                )
                for event in feed_events:
                    if event.get("all_day"):
                        if ref_date <= event["date"] <= end_date:
                            events.append(event)
                        continue

                    start_datetime = event.get("start_datetime")
                    if not start_datetime:
                        continue
                    local_start = timezone.localtime(
                        start_datetime, organization_timezone
                    )
                    local_date = local_start.date()
                    if not ref_date <= local_date <= end_date:
                        continue

                    local_event = dict(event)
                    local_event["date"] = local_date
                    local_event["start_datetime"] = local_start
                    local_event["start_time"] = local_start.time().replace(tzinfo=None)
                    end_datetime = event.get("end_datetime")
                    if end_datetime:
                        local_end = timezone.localtime(
                            end_datetime, organization_timezone
                        )
                        local_event["end_datetime"] = local_end
                        local_event["end_time"] = local_end.time().replace(tzinfo=None)
                    events.append(local_event)

        events.sort(key=lambda e: (e["date"], e["start_time"] or datetime.time.min))
    except Exception:
        events = []

    return events[:10]


def _active_digest_students():
    return (
        active_students()
        .filter(
            organization_id__isnull=False,
            organization__is_active=True,
            enrollment__organization_id=F("organization_id"),
            enrollment__student__organization_id=F("organization_id"),
            enrollment__program__organization_id=F("organization_id"),
            enrollment__active=True,
            enrollment__program__active=True,
        )
        .distinct()
    )


def _active_student_enrollments(student):
    organization_id = student.organization_id
    if not student.pk or organization_id is None:
        return []

    return list(
        Enrollment.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student=student,
            student__organization_id=organization_id,
            program__organization_id=organization_id,
            active=True,
            program__active=True,
        )
        .select_related("program")
    )


def _student_outreach_signups(student):
    organization_id = student.organization_id
    if not student.pk or organization_id is None:
        return OutreachSignup.objects.none()

    return (
        OutreachSignup.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student=student,
            student__organization_id=organization_id,
            shift__organization_id=organization_id,
            shift__event__organization_id=organization_id,
        )
        .filter(
            Q(shift__event__program__isnull=True)
            | Q(shift__event__program__organization_id=organization_id)
        )
    )


def _has_inconsistent_financial_enrollment(student):
    organization_id = student.organization_id
    if not student.pk or organization_id is None:
        return False

    inconsistent_enrollments = (
        Enrollment.objects.filter(
            student=student,
            student__organization_id=organization_id,
            program__organization_id=organization_id,
            active=True,
            program__active=True,
        )
        .exclude(organization_id=organization_id)
        .select_related("program")
        .prefetch_related("program__features")
    )
    return any(
        enrollment.program.has_feature("finances")
        for enrollment in inconsistent_enrollments
    )


def compute_attendance_stats(
    person_obj,
    programs: List[Program],
    is_student: bool = True,
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """Compute overall and per-program attendance hours, average weekly hours, and recent days logged."""
    ref_date = reference_date or timezone.localdate()
    total_hours = 0.0
    total_recent_hours = 0.0
    program_attendance = []
    organization_id = getattr(person_obj, "organization_id", None)

    for program in programs:
        if (
            organization_id is None
            or program.organization_id != organization_id
            or not program.has_feature("attendance")
        ):
            continue
        qs = AttendanceSession.objects.filter(
            organization_id=organization_id,
            program=program,
            program__organization_id=organization_id,
        )
        if is_student:
            qs = qs.filter(student=person_obj, student__organization_id=organization_id)
        else:
            qs = qs.filter(adult=person_obj, adult__organization_id=organization_id)

        total_mins = qs.aggregate(total=Sum("duration_minutes"))["total"] or 0
        prog_total_hours = round(total_mins / 60.0, 1)

        # Weeks elapsed matching hours chart logic
        if program.start_date:
            overall_start_date = program.start_date
        else:
            earliest = qs.order_by("check_in").first()
            overall_start_date = earliest.check_in.date() if earliest else None

        if overall_start_date:
            days = (ref_date - overall_start_date).days
            weeks_elapsed = max((days + 6) // 7, 1)
        else:
            weeks_elapsed = 1

        prog_avg_per_week = (
            round(prog_total_hours / weeks_elapsed, 1) if weeks_elapsed > 0 else 0.0
        )

        # Recent sessions in past days_ahead
        recent_start = ref_date - datetime.timedelta(days=days_ahead)
        recent_qs = qs.filter(
            check_in__date__gte=recent_start, check_in__date__lte=ref_date
        )
        prog_recent_days = recent_qs.values("check_in__date").distinct().count()
        recent_mins = recent_qs.aggregate(total=Sum("duration_minutes"))["total"] or 0
        prog_recent_hours = round(recent_mins / 60.0, 1)

        total_hours += prog_total_hours
        total_recent_hours += prog_recent_hours

        program_attendance.append(
            {
                "program": program,
                "total_hours": prog_total_hours,
                "avg_hours_per_week": prog_avg_per_week,
                "recent_days": prog_recent_days,
                "recent_hours": prog_recent_hours,
                "week_hours": prog_recent_hours,
            }
        )

    recent_start = ref_date - datetime.timedelta(days=days_ahead)
    all_qs = AttendanceSession.objects.filter(
        organization_id=organization_id,
        program__in=programs,
        program__organization_id=organization_id,
    )
    if is_student:
        all_qs = all_qs.filter(
            student=person_obj, student__organization_id=organization_id
        )
    else:
        all_qs = all_qs.filter(adult=person_obj, adult__organization_id=organization_id)
    recent_all_qs = all_qs.filter(
        check_in__date__gte=recent_start, check_in__date__lte=ref_date
    )
    total_recent_days = recent_all_qs.values("check_in__date").distinct().count()

    overall_avg_per_week = round(
        sum(bp["avg_hours_per_week"] for bp in program_attendance), 1
    )

    return {
        "total_hours": round(total_hours, 1),
        "avg_hours_per_week": overall_avg_per_week,
        "recent_days": total_recent_days,
        "recent_hours": round(total_recent_hours, 1),
        "week_hours": round(total_recent_hours, 1),
        "by_program": program_attendance,
    }


def collect_student_digest_data(
    student: Student,
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """Collect upcoming commitments, open outreach opportunities, attendance, calendar events, and action items for a student."""
    organization = student.organization
    calendar_time_zone = get_organization_timezone_name(organization)
    ref_date = reference_date or get_organization_localdate(organization)
    end_date = ref_date + datetime.timedelta(days=days_ahead)

    organization_id = student.organization_id
    active_enrollments = _active_student_enrollments(student)
    active_programs = [e.program for e in active_enrollments]

    # 1. Confirmed outreach shifts
    confirmed_signups = list(
        _student_outreach_signups(student)
        .filter(shift__date__gte=ref_date, shift__date__lte=end_date)
        .select_related("shift", "shift__event", "shift__event__program")
        .order_by("shift__date", "shift__start_time")
    )

    confirmed_shifts = []
    signed_up_shift_ids = set()
    for s in confirmed_signups:
        signed_up_shift_ids.add(s.shift_id)
        confirmed_shifts.append(
            {
                "event_name": s.shift.event.name,
                "program_name": (
                    s.shift.event.program.name if s.shift.event.program else ""
                ),
                "date": s.shift.date,
                "start_time": s.shift.start_time,
                "end_time": s.shift.end_time,
                "role": s.role,
                "role_display": s.get_role_display(),
                "location_name": s.shift.event.location_name,
                "location_address": s.shift.event.location_address,
                "description": s.shift.event.description,
            }
        )

    # 2. Open outreach opportunities in student's active programs
    open_opportunities = []
    if active_programs:
        local_signups = OutreachSignup.objects.for_organization(organization_id).filter(
            organization_id=organization_id,
            student__organization_id=organization_id,
            shift__organization_id=organization_id,
            shift__event__organization_id=organization_id,
            shift__event__program__organization_id=organization_id,
        )
        shifts = list(
            OutreachShift.objects.for_organization(organization_id)
            .filter(
                organization_id=organization_id,
                event__organization_id=organization_id,
                event__program__in=active_programs,
                event__program__organization_id=organization_id,
                date__gte=ref_date,
                date__lte=end_date,
            )
            .exclude(id__in=signed_up_shift_ids)
            .select_related("event", "event__program")
            .prefetch_related(Prefetch("signups", queryset=local_signups))
            .order_by("date", "start_time")
        )

        for sh in shifts:
            signups = list(sh.signups.all())
            n_champions = sum(
                1 for signup in signups if signup.role == OutreachSignup.CHAMPION
            )
            n_helpers = sum(
                1 for signup in signups if signup.role == OutreachSignup.HELPER
            )

            needs_champ = n_champions < sh.max_champions
            needs_help = n_helpers < sh.max_helpers
            if needs_champ or needs_help:
                open_opportunities.append(
                    {
                        "event_name": sh.event.name,
                        "program_name": (
                            sh.event.program.name if sh.event.program else ""
                        ),
                        "date": sh.date,
                        "start_time": sh.start_time,
                        "end_time": sh.end_time,
                        "location_name": sh.event.location_name,
                        "location_address": sh.event.location_address,
                        "needs_champions": needs_champ,
                        "open_champion_slots": max(0, sh.max_champions - n_champions),
                        "needs_helpers": needs_help,
                        "open_helper_slots": max(0, sh.max_helpers - n_helpers),
                    }
                )

    open_opportunities = open_opportunities[:5]

    # 3. Outreach total stats
    all_signups = list(
        _student_outreach_signups(student).select_related("shift", "shift__event")
    )
    outreach_stats = compute_outreach_stats(all_signups)
    completed_events_count = len(
        {s.shift.event_id for s in all_signups if s.shift.is_past and s.is_finalized}
    )
    outreach_summary = {
        "total_hours": round(outreach_stats["total_outreach_hours"], 1),
        "completed_events": completed_events_count,
        "championed_count": outreach_stats["championed_count"],
        "pending_hours": round(outreach_stats["pending_outreach_hours"], 1),
    }

    # 4. Attendance snapshot with weekly averages and recent days
    attendance_stats = compute_attendance_stats(
        student,
        programs=active_programs,
        is_student=True,
        days_ahead=days_ahead,
        reference_date=ref_date,
    )

    # 5. Travel highlights (if travel app installed & feature active)
    travel_highlights = []
    try:
        from travel.models import TravelSignup

        travel_signups = []
        if organization_id is not None:
            travel_signups = list(
                TravelSignup.objects.for_organization(organization_id)
                .filter(
                    organization_id=organization_id,
                    student=student,
                    student__organization_id=organization_id,
                    event__organization_id=organization_id,
                    event__end_date__gte=ref_date,
                    event__start_date__lte=end_date,
                )
                .filter(
                    Q(event__program__isnull=True)
                    | Q(event__program__organization_id=organization_id)
                )
                .filter(
                    Q(departure__isnull=True)
                    | Q(
                        departure__organization_id=organization_id,
                        departure__event_id=F("event_id"),
                    )
                )
                .select_related("event")
            )
        for ts in travel_signups:
            travel_highlights.append(
                {
                    "event_name": ts.event.name,
                    "start_date": ts.event.start_date,
                    "end_date": ts.event.end_date,
                    "status": ts.get_status_display(),
                    "requires_permission_form": ts.event.requires_permission_form,
                }
            )
    except Exception:
        travel_highlights = []

    # 6. Upcoming calendar events from active feeds
    calendar_events = get_upcoming_calendar_events(
        organization=organization,
        user=student.user,
        role="Student",
        days_ahead=days_ahead,
        reference_date=ref_date,
    )

    # 7. Action items & Reminders (Dues, Required documents, Background checks)
    total_balance = Decimal("0.00")
    program_balances = []
    balance_unavailable = _has_inconsistent_financial_enrollment(student)
    balance_calculator = TenantBalanceStatementCalculator(
        student.organization, [student], active_programs
    )
    for program in active_programs:
        if program.has_feature("finances") and not balance_unavailable:
            try:
                balance = balance_calculator.get_balance_data(
                    student, program, can_view_sliding=True
                )["balance"]
            except InconsistentBalanceStatementError:
                balance_unavailable = True
                break
            if balance > 0:
                total_balance += balance
                program_balances.append({"program": program, "balance": float(balance)})

    if balance_unavailable:
        program_balances = []

    missing_docs = []
    if active_programs:
        try:
            from programs.models import ProgramDocument, StudentDocument

            local_submissions = StudentDocument.objects.filter(
                student=student,
                student__organization_id=organization_id,
                program_document__program__organization_id=organization_id,
            )
            required_documents = (
                ProgramDocument.objects.filter(
                    program_id__in=[program.pk for program in active_programs],
                    program__organization_id=organization_id,
                    is_required=True,
                    is_active=True,
                )
                .select_related("program")
                .prefetch_related(
                    Prefetch(
                        "student_submissions",
                        queryset=local_submissions,
                        to_attr="local_submissions",
                    )
                )
            )
            missing_docs = [
                document
                for document in required_documents
                if not document.local_submissions
            ]
        except Exception:
            missing_docs = []

    needs_bg = False
    if (
        active_programs
        and student.date_of_birth
        and student.date_of_birth != datetime.date(1900, 1, 1)
    ):
        try:
            needs_bg = student.needs_background_check()
        except Exception:
            needs_bg = False

    action_items = {
        "total_balance_due": (None if balance_unavailable else float(total_balance)),
        "balance_unavailable": balance_unavailable,
        "program_balances": program_balances,
        "missing_documents": missing_docs,
        "needs_background_check": needs_bg,
        "has_action_items": bool(
            balance_unavailable or total_balance > 0 or missing_docs or needs_bg
        ),
    }

    has_content = bool(
        confirmed_shifts
        or open_opportunities
        or attendance_stats["total_hours"] > 0
        or outreach_summary["total_hours"] > 0
        or travel_highlights
        or calendar_events
        or action_items["has_action_items"]
    )

    return {
        "student": student,
        "days_ahead": days_ahead,
        "reference_date": ref_date,
        "calendar_time_zone": calendar_time_zone,
        "end_date": end_date,
        "confirmed_shifts": confirmed_shifts,
        "open_opportunities": open_opportunities,
        "outreach_summary": outreach_summary,
        "attendance_stats": attendance_stats,
        "travel_highlights": travel_highlights,
        "calendar_events": calendar_events,
        "action_items": action_items,
        "has_content": has_content,
    }


def collect_parent_digest_data(
    adult: Adult,
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """Collect commitments, updates, and calendar events for all active enrolled students of a parent."""
    organization = adult.organization
    calendar_time_zone = get_organization_timezone_name(organization)
    ref_date = reference_date or get_organization_localdate(organization)
    end_date = ref_date + datetime.timedelta(days=days_ahead)
    organization_id = adult.organization_id

    linked_students = []
    if adult.pk and organization_id is not None:
        active_student_ids = (
            active_students(organization_id)
            .filter(
                organization_id=organization_id,
                enrollment__organization_id=organization_id,
                enrollment__student__organization_id=organization_id,
                enrollment__program__organization_id=organization_id,
                enrollment__active=True,
                enrollment__program__active=True,
            )
            .values("pk")
        )
        relationships = (
            AdultStudentRelationship.objects.for_organization(organization_id)
            .filter(
                organization_id=organization_id,
                adult=adult,
                adult__organization_id=organization_id,
                student__organization_id=organization_id,
                student_id__in=active_student_ids,
            )
            .select_related("student__organization__organization_settings")
            .order_by("student__last_name", "student__preferred_first_name")
        )
        linked_students = list(
            {
                relationship.student_id: relationship.student
                for relationship in relationships
            }.values()
        )
    students_data = []

    for s in linked_students:
        s_data = collect_student_digest_data(
            s, days_ahead=days_ahead, reference_date=ref_date
        )
        if s_data["has_content"]:
            students_data.append(s_data)

    calendar_events = get_upcoming_calendar_events(
        organization=organization,
        user=adult.user,
        role="Parent",
        days_ahead=days_ahead,
        reference_date=ref_date,
    )

    chaperone_signups = []
    try:
        from travel.models import TravelParentChaperoneSignup

        chaperones = []
        if organization_id is not None:
            chaperones = list(
                TravelParentChaperoneSignup.objects.for_organization(organization_id)
                .filter(
                    organization_id=organization_id,
                    adult=adult,
                    adult__organization_id=organization_id,
                    event__organization_id=organization_id,
                    event__end_date__gte=ref_date,
                    event__start_date__lte=end_date,
                )
                .filter(
                    Q(event__program__isnull=True)
                    | Q(event__program__organization_id=organization_id)
                )
                .filter(
                    Q(departure__isnull=True)
                    | Q(
                        departure__organization_id=organization_id,
                        departure__event_id=F("event_id"),
                    )
                )
                .select_related("event")
            )
        for cs in chaperones:
            chaperone_signups.append(
                {
                    "event_name": cs.event.name,
                    "start_date": cs.event.start_date,
                    "end_date": cs.event.end_date,
                }
            )
    except Exception:
        chaperone_signups = []

    has_upcoming_events = bool(
        calendar_events
        or chaperone_signups
        or any(
            s_data["confirmed_shifts"]
            or s_data["open_opportunities"]
            or s_data["travel_highlights"]
            for s_data in students_data
        )
    )
    has_content = (
        any(student_data["has_content"] for student_data in students_data)
        or bool(calendar_events)
        or bool(chaperone_signups)
    )

    return {
        "adult": adult,
        "days_ahead": days_ahead,
        "reference_date": ref_date,
        "calendar_time_zone": calendar_time_zone,
        "end_date": end_date,
        "students_data": students_data,
        "calendar_events": calendar_events,
        "chaperone_signups": chaperone_signups,
        "has_upcoming_events": has_upcoming_events,
        "has_content": has_content,
    }


def _mentor_onboarding_summary(
    adult: Adult, onboarding_preloaded: bool = False
) -> Dict[str, Any]:
    if (
        not onboarding_preloaded or not hasattr(adult, "onboarding_steps")
    ) and adult.organization_id:
        from programs.mentor_onboarding import populate_mentor_onboarding_progress

        populate_mentor_onboarding_progress([adult], adult.organization)

    rows = getattr(adult, "onboarding_steps", [])
    incomplete_rows = [row for row in rows if not row["is_complete"]]
    mentor_remaining = sum(
        row["kind"] == "agreements"
        or (row["kind"] == "custom" and row.get("mentor_can_complete", False))
        for row in incomplete_rows
    )
    total = getattr(adult, "onboarding_total", len(rows))
    completed = getattr(adult, "onboarding_completed", 0)
    return {
        "completed": completed,
        "total": total,
        "percent": getattr(adult, "onboarding_percent", 0),
        "mentor_remaining": mentor_remaining,
        "has_incomplete": bool(incomplete_rows),
        "profile_path": reverse("adult_detail", args=[adult.pk]),
    }


def collect_mentor_digest_data(
    adult: Adult,
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
    onboarding_preloaded: bool = False,
) -> Dict[str, Any]:
    """Collect mentor commitments, shifts needing support, attendance stats, calendar events, and action items."""
    organization = adult.organization
    calendar_time_zone = get_organization_timezone_name(organization)
    ref_date = reference_date or get_organization_localdate(organization)
    end_date = ref_date + datetime.timedelta(days=days_ahead)

    # 1. Confirmed mentor signups
    organization_id = adult.organization_id
    confirmed_signups = list(
        OutreachMentorSignup.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            adult=adult,
            adult__organization_id=organization_id,
            shift__organization_id=organization_id,
            shift__event__organization_id=organization_id,
            shift__date__gte=ref_date,
            shift__date__lte=end_date,
        )
        .filter(
            Q(shift__event__program__isnull=True)
            | Q(shift__event__program__organization_id=organization_id)
        )
        .select_related("shift", "shift__event", "shift__event__program")
        .order_by("shift__date", "shift__start_time")
    )

    confirmed_shifts = []
    signed_up_shift_ids = set()
    for s in confirmed_signups:
        signed_up_shift_ids.add(s.shift_id)
        confirmed_shifts.append(
            {
                "event_name": s.shift.event.name,
                "program_name": (
                    s.shift.event.program.name if s.shift.event.program else ""
                ),
                "date": s.shift.date,
                "start_time": s.shift.start_time,
                "end_time": s.shift.end_time,
                "location_name": s.shift.event.location_name,
                "location_address": s.shift.event.location_address,
                "description": s.shift.event.description,
            }
        )

    # 2. Needs support shifts across active programs
    local_student_signups = (
        OutreachSignup.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student__organization_id=organization_id,
            shift__organization_id=organization_id,
            shift__event__organization_id=organization_id,
            shift__event__program__organization_id=organization_id,
        )
        .select_related("student")
    )
    local_mentor_signups = (
        OutreachMentorSignup.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            adult__organization_id=organization_id,
            shift__organization_id=organization_id,
            shift__event__organization_id=organization_id,
            shift__event__program__organization_id=organization_id,
        )
        .select_related("adult")
    )
    upcoming_shifts = list(
        OutreachShift.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            event__organization_id=organization_id,
            event__program__organization_id=organization_id,
            event__program__active=True,
            date__gte=ref_date,
            date__lte=end_date,
        )
        .select_related("event", "event__program")
        .prefetch_related(
            Prefetch("signups", queryset=local_student_signups),
            Prefetch("mentor_signups", queryset=local_mentor_signups),
        )
        .order_by("date", "start_time")
    )

    needs_support_shifts = []
    for sh in upcoming_shifts:
        signups = list(sh.signups.all())
        mentor_signups = list(sh.mentor_signups.all())
        n_champions = sum(
            1 for signup in signups if signup.role == OutreachSignup.CHAMPION
        )
        n_helpers = sum(1 for signup in signups if signup.role == OutreachSignup.HELPER)
        n_mentors = len(mentor_signups)

        open_champion_slots = max(0, sh.max_champions - n_champions)
        open_helper_slots = max(0, sh.max_helpers - n_helpers)
        needs_champ = open_champion_slots > 0
        needs_help = open_helper_slots > 0
        needs_mentor = n_mentors == 0

        if needs_mentor or needs_champ or needs_help:
            needs_support_shifts.append(
                {
                    "event_name": sh.event.name,
                    "program_name": (sh.event.program.name if sh.event.program else ""),
                    "date": sh.date,
                    "start_time": sh.start_time,
                    "end_time": sh.end_time,
                    "location_name": sh.event.location_name,
                    "location_address": sh.event.location_address,
                    "needs_mentors": needs_mentor,
                    "mentor_count": n_mentors,
                    "needs_champions": needs_champ,
                    "open_champion_slots": open_champion_slots,
                    "needs_helpers": needs_help,
                    "open_helper_slots": open_helper_slots,
                }
            )

    needs_support_shifts = needs_support_shifts[:8]

    # 3. Mentor attendance hours
    active_progs = list(
        Program.objects.for_organization(organization_id).filter(
            organization_id=organization_id, active=True
        )
    )
    attendance_stats = compute_attendance_stats(
        adult,
        programs=active_progs,
        is_student=False,
        days_ahead=days_ahead,
        reference_date=ref_date,
    )

    # 4. Travel commitments
    travel_highlights = []
    try:
        from programs.permission_views import can_user_read
        from travel.models import TravelMentorSignup

        if adult.user and can_user_read(
            adult.user, "travel_details", org=adult.organization
        ):
            travel_signups = list(
                TravelMentorSignup.objects.for_organization(organization_id)
                .filter(
                    organization_id=organization_id,
                    adult=adult,
                    adult__organization_id=organization_id,
                    event__organization_id=organization_id,
                    event__end_date__gte=ref_date,
                    event__start_date__lte=end_date,
                )
                .select_related("event")
                .filter(
                    Q(event__program__isnull=True)
                    | Q(event__program__organization_id=organization_id)
                )
                .filter(
                    Q(departure__isnull=True)
                    | Q(
                        departure__organization_id=organization_id,
                        departure__event_id=F("event_id"),
                    )
                )
            )
            for ts in travel_signups:
                travel_highlights.append(
                    {
                        "event_name": ts.event.name,
                        "start_date": ts.event.start_date,
                        "end_date": ts.event.end_date,
                        "is_driver": ts.is_driver,
                    }
                )
    except Exception:
        travel_highlights = []

    # 5. Upcoming calendar events from active feeds
    calendar_events = get_upcoming_calendar_events(
        organization=organization,
        user=adult.user,
        role="Mentor",
        days_ahead=days_ahead,
        reference_date=ref_date,
    )

    # 6. Action items (Pending Agreements, Clearances)
    pending_agreements = []
    try:
        from programs.models import MentorAgreement, MentorAgreementAcceptance

        if adult.organization_id and not adult.has_accepted_current_agreement():
            accepted_ids = MentorAgreementAcceptance.objects.filter(
                organization_id=adult.organization_id, adult=adult
            ).values_list("agreement_id", flat=True)
            pending_agreements = list(
                MentorAgreement.objects.filter(
                    organization_id=adult.organization_id, is_active=True
                ).exclude(id__in=accepted_ids)
            )
    except Exception:
        pending_agreements = []

    needs_bg = False
    try:
        if hasattr(adult, "needs_background_check"):
            needs_bg = adult.needs_background_check()
    except Exception:
        needs_bg = False

    onboarding = _mentor_onboarding_summary(adult, onboarding_preloaded)
    action_items = {
        "has_pending_agreements": bool(pending_agreements),
        "pending_agreements": pending_agreements,
        "needs_background_check": needs_bg,
        "has_action_items": bool(
            pending_agreements or needs_bg or onboarding["has_incomplete"]
        ),
    }

    has_content = bool(
        confirmed_shifts
        or needs_support_shifts
        or attendance_stats["total_hours"] > 0
        or travel_highlights
        or calendar_events
        or action_items["has_action_items"]
    )

    return {
        "adult": adult,
        "days_ahead": days_ahead,
        "reference_date": ref_date,
        "calendar_time_zone": calendar_time_zone,
        "end_date": end_date,
        "confirmed_shifts": confirmed_shifts,
        "needs_support_shifts": needs_support_shifts,
        "attendance_stats": attendance_stats,
        "travel_highlights": travel_highlights,
        "calendar_events": calendar_events,
        "action_items": action_items,
        "onboarding": onboarding,
        "has_content": has_content,
    }


def get_weekly_digest_recipients(
    role: str = "all",
    days_ahead: int = 7,
    reference_date: Optional[datetime.date] = None,
) -> List[Dict[str, Any]]:
    """Determine all recipient targets and build their digest data."""
    ref_date = reference_date
    targets = []
    active_student_qs = _active_digest_students().select_related(
        "user", "organization__organization_settings"
    )

    # 1. Students
    if role in ("all", "student"):
        for st in active_student_qs:
            email = profile_contact_email(st)
            if email:
                student_digest_data = collect_student_digest_data(
                    st, days_ahead=days_ahead, reference_date=ref_date
                )
                targets.append(
                    {
                        "role": "student",
                        "user": st.user,
                        "recipient_obj": st,
                        "email": email,
                        "data": student_digest_data,
                    }
                )
            else:
                logger.warning(
                    "Weekly digest skipped: student profile %s in organization %s has no contact email.",
                    st.pk,
                    st.organization_id,
                )

    # 2. Parents (strictly opted in via email_updates=True)
    if role in ("all", "parent"):
        parent_candidates = {}
        missing_parent_ids = set()
        parent_relationships = (
            AdultStudentRelationship.objects.filter(
                student__in=active_student_qs,
                adult__is_parent=True,
                adult__email_updates=True,
                adult__organization_id=F("organization_id"),
            )
            .filter(organization_id=F("student__organization_id"))
            .select_related(
                "adult", "adult__user", "adult__organization__organization_settings"
            )
            .order_by("adult_id")
        )
        for relationship in parent_relationships:
            parent = relationship.adult
            if not getattr(parent, "login_enabled", True):
                continue
            email = profile_contact_email(parent)
            if email:
                parent_candidates[parent.pk] = (parent, email)
            elif parent.pk not in missing_parent_ids:
                missing_parent_ids.add(parent.pk)
                logger.warning(
                    "Weekly digest skipped: parent profile %s in organization %s has no contact email.",
                    parent.pk,
                    parent.organization_id,
                )

        for adult_pk, (adult, email) in parent_candidates.items():
            parent_digest_data = collect_parent_digest_data(
                adult, days_ahead=days_ahead, reference_date=ref_date
            )
            targets.append(
                {
                    "role": "parent",
                    "user": adult.user,
                    "recipient_obj": adult,
                    "email": email,
                    "data": parent_digest_data,
                }
            )

    # 3. Mentors
    if role in ("all", "mentor"):
        mentors = (
            active_mentors()
            .filter(
                login_enabled=True,
                organization_id__isnull=False,
                organization__is_active=True,
            )
            .select_related("user", "organization__organization_settings")
        )
        mentor_candidates = []
        mentors_by_organization = {}
        for m in mentors:
            email = profile_contact_email(m)
            if email:
                mentor_candidates.append((m, email))
                mentors_by_organization.setdefault(m.organization_id, []).append(m)
            else:
                logger.warning(
                    "Weekly digest skipped: mentor profile %s in organization %s has no contact email.",
                    m.pk,
                    m.organization_id,
                )

        from programs.mentor_onboarding import populate_mentor_onboarding_progress

        for organization_id, organization_mentors in mentors_by_organization.items():
            populate_mentor_onboarding_progress(
                organization_mentors, organization_mentors[0].organization
            )

        for m, email in mentor_candidates:
            mentor_digest_data = collect_mentor_digest_data(
                m,
                days_ahead=days_ahead,
                reference_date=ref_date,
                onboarding_preloaded=True,
            )
            targets.append(
                {
                    "role": "mentor",
                    "user": m.user,
                    "recipient_obj": m,
                    "email": email,
                    "data": mentor_digest_data,
                }
            )

    return targets
