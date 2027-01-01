from __future__ import annotations

from datetime import timezone as dt_timezone

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive, make_aware

from attendance.models import AttendanceEvent, AttendanceSession
from attendance.services import resolve_card_by_uid
from programs.models import Program, Student

from .framework import ImportField, _as_text
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult


def _parse_utc(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if hasattr(value, "tzinfo"):
        dt = value
    else:
        dt = parse_datetime(str(value).strip())
    if not dt:
        raise ValueError(
            f"Expected a UTC datetime like 2026-10-28T14:30:00Z but got '{value}'."
        )
    if is_naive(dt):
        dt = make_aware(dt, timezone=timezone.get_current_timezone())
    return dt.astimezone(dt_timezone.utc)


def _parse_team_number(value):
    s = _as_text(value)
    if not s:
        return None
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    if not s.lstrip("-").isdigit():
        raise ValueError(f"Expected a team number but got '{value}'.")
    n = int(s)
    if n <= 0:
        return None
    return n


def _attendance_fields():
    return [
        ImportField("first_name", "First name", aliases=["First Name"]),
        ImportField("last_name", "Last name", aliases=["Last Name"]),
        ImportField("rfid_uid", "RFID UID", aliases=["RFID", "rfid"]),
        ImportField(
            "time_in",
            "Time in (UTC)",
            required=True,
            aliases=["Time In (UTC)", "time_in_utc", "Time In"],
            parser=_parse_utc,
        ),
        ImportField(
            "time_out",
            "Time out (UTC)",
            aliases=["Time Out (UTC)", "time_out_utc", "Time Out"],
            parser=_parse_utc,
        ),
        ImportField(
            "visitor_team_number",
            "Visitor team number",
            aliases=["Team Number", "team_number", "Team"],
            parser=_parse_team_number,
        ),
    ]


def _find_student(org, first, last, rfid):
    if rfid:
        card = resolve_card_by_uid(str(rfid).strip(), organization=org)
        if card and card.student:
            return card.student
    fn = (first or "").strip()
    ln = (last or "").strip()
    if fn and ln:
        students = Student.objects.for_organization(org)
        student = students.filter(
            preferred_first_name__iexact=fn, last_name__iexact=ln
        ).first()
        if student:
            return student
        student = students.filter(
            legal_first_name__iexact=fn, last_name__iexact=ln
        ).first()
        if student:
            return student
    return None


def commit_attendance_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    program_id = (ctx.options or {}).get("program_id")
    if not program_id:
        return RowResult(0, "error", "Select a program for attendance import.")
    program = Program.objects.for_organization(org).filter(pk=program_id).first()
    if not program:
        return RowResult(0, "error", "Selected program was not found.")
    if not program.has_feature("attendance"):
        return RowResult(
            0, "error", "Attendance is not enabled for the selected program."
        )

    first = _as_text(data.get("first_name"))
    last = _as_text(data.get("last_name"))
    rfid = _as_text(data.get("rfid_uid"))
    check_in = data.get("time_in")
    check_out = data.get("time_out")
    visitor_team_number = data.get("visitor_team_number")
    if not check_in:
        return RowResult(0, "error", "Time in is required.")

    student = _find_student(org, first, last, rfid)
    visitor_name = ""
    if not student:
        if first or last:
            visitor_name = (first + " " + last).strip()
        elif rfid:
            visitor_name = f"RFID {rfid}"
        else:
            visitor_name = "Unknown"

    with transaction.atomic():
        if student:
            existing = (
                AttendanceSession.objects.for_organization(org)
                .filter(program=program, student=student, check_in=check_in)
                .first()
            )
        else:
            existing = (
                AttendanceSession.objects.for_organization(org)
                .filter(
                    program=program,
                    student__isnull=True,
                    visitor_name=visitor_name,
                    check_in=check_in,
                )
                .first()
            )

        if existing:
            changed_fields = []
            if check_out and (
                not existing.check_out or existing.check_out != check_out
            ):
                # fill_blanks/overwrite can update checkout; add_only does not
                if policy != POLICY_ADD_ONLY and (
                    policy == "overwrite" or existing.check_out is None
                ):
                    existing.check_out = check_out
                    existing.recompute_duration()
                    changed_fields.extend(
                        ["check_out", "duration_minutes", "updated_at"]
                    )
            if (
                (not student)
                and visitor_team_number
                and existing.visitor_team_number != visitor_team_number
            ):
                if policy != POLICY_ADD_ONLY and (
                    policy == "overwrite" or existing.visitor_team_number is None
                ):
                    existing.visitor_team_number = visitor_team_number
                    changed_fields.append("visitor_team_number")
            if changed_fields:
                if not dry_run:
                    existing.save(update_fields=changed_fields)
                return RowResult(
                    0,
                    "update",
                    f"Updated attendance session for {(student.display_name if student else visitor_name)}.",
                )
            return RowResult(
                0,
                "unchanged" if policy != POLICY_ADD_ONLY else "skip",
                "Matching attendance session already exists.",
            )

        if dry_run:
            return RowResult(
                0,
                "create",
                f"Would create attendance session for {(student.display_name if student else visitor_name)}.",
            )

        open_event = AttendanceEvent.objects.create(
            organization=org,
            program=program,
            student=student,
            visitor_name=visitor_name if not student else "",
            visitor_team_number=visitor_team_number if not student else None,
            rfid_uid=rfid or "",
            kiosk=None,
            event_type=AttendanceEvent.IN,
            occurred_at=check_in,
            source="import",
            notes="Imported from CSV",
        )
        close_event = None
        if check_out:
            close_event = AttendanceEvent.objects.create(
                organization=org,
                program=program,
                student=student,
                visitor_name=visitor_name if not student else "",
                visitor_team_number=visitor_team_number if not student else None,
                rfid_uid=rfid or "",
                kiosk=None,
                event_type=AttendanceEvent.OUT,
                occurred_at=check_out,
                source="import",
                notes="Imported from CSV",
            )
        session = AttendanceSession(
            organization=org,
            program=program,
            student=student,
            visitor_name=visitor_name if not student else "",
            visitor_team_number=visitor_team_number if not student else None,
            check_in=check_in,
            check_out=check_out,
            open_event=open_event,
            close_event=close_event,
            notes="Imported from CSV",
        )
        if check_out:
            session.recompute_duration()
        session.save()
        return RowResult(
            0,
            "create",
            f"Created attendance session for {(student.display_name if student else visitor_name)}.",
        )


def attendance_spec():
    return ImportSpec(
        key="attendance",
        label="Attendance Sessions",
        description="Import attendance check-in/check-out records into a selected program.",
        permission="programs.change_student",
        model_label="AttendanceSession",
        fields=_attendance_fields(),
        match_fields=[
            ("default", "Match by RFID/name + exact check-in time (automatic)")
        ],
        default_match="default",
        commit_row=commit_attendance_row,
        preview_row=commit_attendance_row,
        extra_options=[{"name": "program_id", "label": "Program", "type": "program"}],
    )
