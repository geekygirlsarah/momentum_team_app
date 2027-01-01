from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import Enrollment, Group, Program, Student, Team

from .framework import ImportField, _as_text, _parse_bool, _parse_date
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult
from .specs_common import _find_student


def _enrollment_fields():
    return [
        ImportField(
            "student_org_account_id",
            "Student org account ID",
            aliases=["Andrew ID", "AndrewID", "Account ID", "org_account_id"],
        ),
        ImportField(
            "student_legal_first_name",
            "Student legal first name",
            aliases=["Legal First Name"],
        ),
        ImportField(
            "student_first_name",
            "Student first name",
            aliases=["First Name", "Preferred First Name"],
        ),
        ImportField("student_last_name", "Student last name", aliases=["Last Name"]),
        ImportField(
            "student_date_of_birth",
            "Student date of birth",
            aliases=["Date of Birth", "DOB"],
            parser=_parse_date,
        ),
        ImportField(
            "active",
            "Active in program",
            parser=_parse_bool,
            aliases=["Enrolled Active"],
        ),
        ImportField("team_number", "Team number", aliases=["Team #"]),
        ImportField("team_type", "Team type"),
        ImportField("group_name", "Program group name", aliases=["Group"]),
    ]


def commit_enrollment_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    program_id = (ctx.options or {}).get("program_id")
    if not program_id:
        return RowResult(0, "error", "Select a program for enrollment import.")
    program = Program.objects.for_organization(org).filter(pk=program_id).first()
    if not program:
        return RowResult(0, "error", "Selected program was not found.")

    student_data = {
        "org_account_id": data.get("student_org_account_id"),
        "legal_first_name": data.get("student_legal_first_name")
        or data.get("student_first_name"),
        "preferred_first_name": data.get("student_first_name"),
        "last_name": data.get("student_last_name"),
        "date_of_birth": data.get("student_date_of_birth"),
    }
    match_mode = (ctx.options or {}).get("match_mode") or "name_dob"
    student, err = _find_student(org, student_data, match_mode)
    if err:
        return RowResult(0, "skip", err)
    if not student:
        return RowResult(0, "skip", "No matching student found (row not changed).")

    team = None
    team_number = _as_text(data.get("team_number"))
    team_type = _as_text(data.get("team_type")).upper()
    if team_number:
        team_number_clean = (
            team_number[:-2]
            if team_number.endswith(".0") and team_number[:-2].isdigit()
            else team_number
        )
        if team_number_clean.isdigit():
            tqs = Team.objects.for_organization(org).filter(
                number=int(team_number_clean)
            )
            if team_type:
                tqs = tqs.filter(team_type=team_type)
            if tqs.count() == 1:
                team = tqs.first()
            elif tqs.count() > 1:
                return RowResult(0, "skip", "Multiple teams match; specify team type.")
            else:
                return RowResult(
                    0, "skip", f"Team {team_type} {team_number_clean} was not found."
                )
        else:
            return RowResult(0, "error", f"Team number '{team_number}' is not valid.")

    group = None
    group_name = _as_text(data.get("group_name"))
    if group_name:
        gqs = Group.objects.for_organization(org).filter(
            program=program, name__iexact=group_name
        )
        if gqs.count() == 1:
            group = gqs.first()
        elif gqs.count() > 1:
            return RowResult(0, "skip", "Multiple program groups match that name.")
        else:
            return RowResult(
                0,
                "skip",
                f"Program group '{group_name}' was not found for this program.",
            )

    with transaction.atomic():
        enrollment = (
            Enrollment.objects.for_organization(org)
            .filter(student=student, program=program)
            .first()
        )
        if enrollment is None:
            if dry_run:
                return RowResult(
                    0, "create", f"Would enroll {student.display_name} in {program}."
                )
            enrollment = Enrollment.objects.create(
                organization=org,
                student=student,
                program=program,
                team=team,
                active=(
                    bool(data.get("active")) if data.get("active") is not None else True
                ),
            )
            if group:
                enrollment.groups.set([group])
            return RowResult(
                0, "create", f"Enrolled {student.display_name} in {program}."
            )

        if policy == POLICY_ADD_ONLY:
            return RowResult(
                0,
                "skip",
                f"{student.display_name} is already enrolled; existing record left unchanged.",
            )

        changed = False
        fields = []
        if data.get("active") is not None and enrollment.active != bool(
            data.get("active")
        ):
            enrollment.active = bool(data.get("active"))
            fields.append("active")
            changed = True
        if team is not None and enrollment.team_id != team.pk:
            if policy == "overwrite" or enrollment.team_id is None:
                enrollment.team = team
                fields.append("team")
                changed = True
        if changed and not dry_run:
            enrollment.save(update_fields=fields)
        if group is not None:
            current = set(enrollment.groups.values_list("pk", flat=True))
            if group.pk not in current:
                if policy == "overwrite":
                    if not dry_run:
                        enrollment.groups.set([group])
                    changed = True
                elif policy == "fill_blanks" and not current:
                    if not dry_run:
                        enrollment.groups.set([group])
                    changed = True
        if changed:
            return RowResult(
                0, "update", f"Updated enrollment for {student.display_name}."
            )
        return RowResult(
            0, "unchanged", f"Enrollment already up to date for {student.display_name}."
        )


def enrollment_spec():
    return ImportSpec(
        key="enrollments",
        label="Program Enrollments",
        description="Enroll existing students into a selected program (optionally set team/group/active).",
        permission="programs.change_student",
        model_label="Enrollment",
        fields=_enrollment_fields(),
        match_fields=[
            ("name_dob", "Student name + date of birth"),
            ("org_account_id", "Student org account ID"),
        ],
        default_match="name_dob",
        commit_row=commit_enrollment_row,
        preview_row=commit_enrollment_row,
        extra_options=[{"name": "program_id", "label": "Program", "type": "program"}],
    )
