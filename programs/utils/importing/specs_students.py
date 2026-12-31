from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Group,
    Program,
    RaceEthnicity,
    School,
    Student,
    Team,
)
from programs.utils.email_coordination import claim_profile_emails

from .engine import apply_update_policy
from .framework import ImportField, _as_text, _parse_bool, _parse_date, _parse_int
from .spec import POLICY_ADD_ONLY, ImportContext, ImportSpec, RowResult
from .specs_common import _find_student, _normalize_rel, _parse_year, _resolve_school
from .specs_people import _adult_fields, _student_fields, _upsert_adult


def commit_student_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    match_mode = (ctx.options or {}).get("match_mode") or "name_dob"
    legal_first = _as_text(data.get("legal_first_name"))
    preferred_first = _as_text(data.get("preferred_first_name"))
    # Common CSVs provide only "First Name"; accept it as legal name when needed.
    if not legal_first and preferred_first:
        legal_first = preferred_first
        preferred_first = ""
    first = preferred_first or legal_first
    last = _as_text(data.get("last_name"))
    dob = data.get("date_of_birth")
    if not legal_first or not last:
        return RowResult(0, "error", "First name and last name are required.")
    if dob is None:
        return RowResult(0, "error", "Date of birth is required (YYYY-MM-DD).")

    existing, match_error = _find_student(org, data, match_mode)
    if match_error:
        return RowResult(0, "skip", match_error)

    school, school_note = _resolve_school(org, data.get("school_name"))
    personal_email = _as_text(data.get("personal_email")).lower() or None
    org_email = _as_text(data.get("org_email")).lower() or None
    with transaction.atomic():
        claim_profile_emails(org, [personal_email, org_email])
        race_text = _as_text(data.get("race_ethnicity"))
        race_opts = (
            RaceEthnicity.match_from_text(race_text, organization=org)
            if race_text
            else RaceEthnicity.objects.none()
        )

        if existing is None:
            student = Student(
                organization=org,
                legal_first_name=legal_first,
                preferred_first_name=(
                    _as_text(data.get("preferred_first_name")) or None
                ),
                last_name=last,
                pronouns=_as_text(data.get("pronouns")) or None,
                date_of_birth=dob,
                address=_as_text(data.get("address")) or None,
                city=_as_text(data.get("city")) or None,
                state=_as_text(data.get("state")) or None,
                zip_code=_as_text(data.get("zip_code")) or None,
                phone_number=_as_text(data.get("phone_number")) or None,
                phone_type="cell" if _as_text(data.get("phone_number")) else None,
                can_receive_texts=bool(_as_text(data.get("phone_number"))),
                personal_email=personal_email,
                org_account_id=_as_text(data.get("org_account_id")) or None,
                org_email=org_email,
                tshirt_size=_as_text(data.get("tshirt_size")) or None,
                seen_once=(
                    bool(data.get("seen_once"))
                    if data.get("seen_once") is not None
                    else False
                ),
                on_discord=(
                    bool(data.get("on_discord"))
                    if data.get("on_discord") is not None
                    else False
                ),
                discord_handle=_as_text(data.get("discord_handle")) or None,
                school=school,
                graduation_year=data.get("graduation_year"),
                graduated=(
                    bool(data.get("graduated"))
                    if data.get("graduated") is not None
                    else False
                ),
            )
            if _as_text(data.get("preferred_first_name")) == legal_first:
                student.preferred_first_name = None
            try:
                student.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if dry_run:
                return RowResult(0, "create", f"Would create {student.display_name}.")
            student.save()
            if race_opts.exists():
                student.race_ethnicities.set(list(race_opts))
            _link_parent(org, student, data, "primary", policy, dry_run=False)
            _link_parent(org, student, data, "secondary", policy, dry_run=False)
            msg = f"Created {student.display_name}."
            if school_note:
                msg += f" {school_note}"
            return RowResult(0, "create", msg)

        # existing
        student = existing
        if policy == POLICY_ADD_ONLY:
            # Don't touch student fields; but also don't touch parents/contacts in add-only mode.
            return RowResult(
                0,
                "skip",
                f"Matched {student.display_name}; existing record left unchanged.",
            )

        updates = {
            "preferred_first_name": _as_text(data.get("preferred_first_name")) or None,
            "pronouns": _as_text(data.get("pronouns")) or None,
            "address": _as_text(data.get("address")) or None,
            "city": _as_text(data.get("city")) or None,
            "state": _as_text(data.get("state")) or None,
            "zip_code": _as_text(data.get("zip_code")) or None,
            "phone_number": _as_text(data.get("phone_number")) or None,
            "personal_email": personal_email,
            "org_account_id": _as_text(data.get("org_account_id")) or None,
            "org_email": org_email,
            "tshirt_size": _as_text(data.get("tshirt_size")) or None,
            "discord_handle": _as_text(data.get("discord_handle")) or None,
        }
        # booleans only when provided
        if data.get("seen_once") is not None:
            updates["seen_once"] = bool(data.get("seen_once"))
        if data.get("on_discord") is not None:
            updates["on_discord"] = bool(data.get("on_discord"))
        if data.get("graduated") is not None:
            updates["graduated"] = bool(data.get("graduated"))
        if data.get("graduation_year") is not None:
            updates["graduation_year"] = data.get("graduation_year")
        if school is not None:
            updates["school"] = school
        if dob is not None:
            updates["date_of_birth"] = dob
        changed = apply_update_policy(student, updates, policy)
        if changed and not dry_run:
            try:
                student.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            student.save()
        # race only when provided and policy allows update
        if race_text and race_opts.exists() and not dry_run:
            student.race_ethnicities.set(list(race_opts))
            changed.append("race_ethnicities")
        # parent links only when policy allows (not add_only)
        _link_parent(org, student, data, "primary", policy, dry_run=dry_run)
        _link_parent(org, student, data, "secondary", policy, dry_run=dry_run)
        if changed:
            msg = f"Updated {student.display_name}."
            if school_note:
                msg += f" {school_note}"
            return RowResult(0, "update" if not dry_run else "update", msg)
        return RowResult(
            0, "unchanged", f"Matched {student.display_name}; no changes needed."
        )


def _link_parent(org, student, data, slot, policy, dry_run=False):
    prefix = f"{slot}_parent_"
    first = _as_text(data.get(prefix + "first_name"))
    last = _as_text(data.get(prefix + "last_name"))
    email = _as_text(data.get(prefix + "email")).lower() or None
    if not (first or last or email):
        return
    # find/create parent adult
    qs = Adult.objects.for_organization(org)
    parent = None
    if email:
        matches = qs.filter(personal_email__iexact=email)
        if matches.count() == 1:
            parent = matches.first()
        elif matches.count() > 1:
            return
    if parent is None and first and last:
        matches = qs.filter(legal_first_name__iexact=first, last_name__iexact=last)
        if matches.count() == 1:
            parent = matches.first()
    if parent is None:
        if dry_run:
            return
        claim_profile_emails(org, [email])
        parent = Adult.objects.create(
            organization=org,
            legal_first_name=first or ((email.split("@")[0]) if email else "Parent"),
            last_name=last or "(contact)",
            personal_email=email,
            is_parent=True,
        )
    else:
        if not parent.is_parent and not dry_run:
            parent.is_parent = True
            parent.save(update_fields=["is_parent", "updated_at"])
        # only update parent fields when policy is overwrite and values provided
        if policy == "overwrite" and not dry_run:
            changed = []
            if first and parent.legal_first_name != first:
                parent.legal_first_name = first
                changed.append("legal_first_name")
            if last and parent.last_name != last:
                parent.last_name = last
                changed.append("last_name")
            if email and (parent.personal_email or "").lower() != email:
                claim_profile_emails(org, [email])
                parent.personal_email = email
                changed.append("personal_email")
            if changed:
                try:
                    parent.full_clean()
                    parent.save()
                except ValidationError:
                    pass
    if dry_run:
        return
    rel, _ = AdultStudentRelationship.objects.for_organization(org).get_or_create(
        organization=org,
        adult=parent,
        student=student,
        defaults={"relationship_to_student": "parent"},
    )
    if slot == "primary" and student.primary_contact_relationship_id != rel.pk:
        student.primary_contact_relationship = rel
        student.save(update_fields=["primary_contact_relationship", "updated_at"])
    if slot == "secondary" and student.secondary_contact_relationship_id != rel.pk:
        student.secondary_contact_relationship = rel
        student.save(update_fields=["secondary_contact_relationship", "updated_at"])


def student_spec():
    return ImportSpec(
        key="students",
        label="Students",
        description="Create or update student profiles. Match carefully to avoid updating the wrong student.",
        permission="programs.add_student",
        model_label="Student",
        fields=_student_fields(),
        match_fields=[
            ("org_account_id", "Org account ID (recommended when available)"),
            ("email", "Email address"),
            ("name_dob", "Legal/preferred first + last name + date of birth"),
        ],
        default_match="name_dob",
        commit_row=commit_student_row,
        preview_row=commit_student_row,
    )
