from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    Group,
    Program,
    School,
    SchoolDistrict,
    Student,
    Team,
)
from programs.permission_views import can_user_write
from programs.utils.email_coordination import claim_profile_emails

from .engine import apply_update_policy
from .framework import ImportField, _as_text, _parse_bool, _parse_date, _parse_int
from .spec import POLICY_ADD_ONLY, ImportContext, ImportSpec, RowResult
from .specs_common import _find_student, _normalize_rel, _parse_choice, _parse_year
from .specs_people import _adult_fields, _upsert_adult
from .specs_students import commit_student_row, student_spec


def commit_parent_row(data, ctx, policy, dry_run=False):
    if dry_run:
        # approximate
        pass
    match_mode = (ctx.options or {}).get("match_mode") or "email"
    return _upsert_adult(
        ctx.organization,
        data,
        role_flag="is_parent",
        policy=policy,
        match_mode=match_mode,
    )


def commit_mentor_row(data, ctx, policy, dry_run=False):
    match_mode = (ctx.options or {}).get("match_mode") or "email"
    return _upsert_adult(
        ctx.organization,
        data,
        role_flag="is_mentor",
        policy=policy,
        match_mode=match_mode,
    )


def commit_alumni_row(data, ctx, policy, dry_run=False):
    match_mode = (ctx.options or {}).get("match_mode") or "email"
    return _upsert_adult(
        ctx.organization,
        data,
        role_flag="is_alumni",
        policy=policy,
        match_mode=match_mode,
    )


def commit_volunteer_row(data, ctx, policy, dry_run=False):
    match_mode = (ctx.options or {}).get("match_mode") or "email"
    return _upsert_adult(
        ctx.organization,
        data,
        role_flag="is_volunteer",
        policy=policy,
        match_mode=match_mode,
    )


def parent_spec():
    return ImportSpec(
        key="parents",
        label="Parents / Guardians",
        description="Create or update parent/guardian contact profiles.",
        permission="programs.add_adult",
        model_label="Adult",
        fields=_adult_fields(),
        match_fields=[
            ("email", "Email address (recommended)"),
            ("name", "First + last name"),
        ],
        default_match="email",
        commit_row=commit_parent_row,
        preview_row=commit_parent_row,
    )


def mentor_spec():
    return ImportSpec(
        key="mentors",
        label="Mentors",
        description="Create or update mentor/volunteer profiles.",
        permission="programs.add_adult",
        model_label="Adult",
        fields=_adult_fields(include_mentor_fields=True),
        match_fields=[
            ("email", "Email address (recommended)"),
            ("name", "First + last name"),
        ],
        default_match="email",
        commit_row=commit_mentor_row,
        preview_row=commit_mentor_row,
    )


def alumni_spec():
    return ImportSpec(
        key="alumni",
        label="Alumni",
        description="Create or update alumni profiles (Adult records marked as alumni).",
        permission="programs.add_adult",
        model_label="Adult",
        fields=_adult_fields(),
        match_fields=[
            ("email", "Email address (recommended)"),
            ("name", "First + last name"),
        ],
        default_match="email",
        commit_row=commit_alumni_row,
        preview_row=commit_alumni_row,
    )


def volunteer_spec():
    return ImportSpec(
        key="volunteers",
        label="Volunteers",
        description="Create or update volunteer profiles (Adult records marked as volunteer).",
        permission="programs.add_adult",
        model_label="Adult",
        fields=_adult_fields(),
        match_fields=[
            ("email", "Email address (recommended)"),
            ("name", "First + last name"),
        ],
        default_match="email",
        commit_row=commit_volunteer_row,
        preview_row=commit_volunteer_row,
    )
