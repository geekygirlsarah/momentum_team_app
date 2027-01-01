from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import Adult, BackgroundCheck, BackgroundCheckType, Student
from programs.permission_views import can_user_write

from .framework import ImportField, _as_text, _parse_bool, _parse_date
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult
from .specs_common import _find_student


def _background_check_fields():
    return [
        ImportField(
            "person_type",
            "Person type",
            required=True,
            aliases=["Type"],
            help_text="student or adult",
        ),
        ImportField(
            "legal_first_name",
            "Legal first name",
            aliases=["First Name", "Preferred First Name"],
        ),
        ImportField("last_name", "Last name", aliases=["Last Name"]),
        ImportField(
            "date_of_birth",
            "Date of birth (student match)",
            aliases=["DOB"],
            parser=_parse_date,
        ),
        ImportField("email", "Email (adult match)", aliases=["Personal Email"]),
        ImportField(
            "org_account_id",
            "Org account ID (student match)",
            aliases=["Andrew ID", "AndrewID", "Account ID"],
        ),
        ImportField(
            "check_type",
            "Clearance type",
            required=True,
            aliases=["Background Check Type", "Check Type"],
        ),
        ImportField("cleared", "Cleared", required=True, parser=_parse_bool),
        ImportField(
            "obtained_date",
            "Obtained date",
            parser=_parse_date,
            aliases=["Date Obtained"],
        ),
    ]


def commit_background_check_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    person_type = _as_text(data.get("person_type")).lower()
    if person_type not in ("student", "adult"):
        return RowResult(0, "error", "Person type must be 'student' or 'adult'.")

    holder = None
    if person_type == "student":
        student_data = {
            "org_account_id": data.get("org_account_id"),
            "legal_first_name": data.get("legal_first_name"),
            "preferred_first_name": data.get("legal_first_name"),
            "last_name": data.get("last_name"),
            "date_of_birth": data.get("date_of_birth"),
            "personal_email": "",
        }
        match_mode = (ctx.options or {}).get("match_mode") or "name_dob"
        holder, err = _find_student(org, student_data, match_mode)
        if err:
            return RowResult(0, "skip", err)
        if not holder:
            return RowResult(0, "skip", "No matching student found.")
    else:
        email = _as_text(data.get("email")).lower()
        first = _as_text(data.get("legal_first_name"))
        last = _as_text(data.get("last_name"))
        qs = Adult.objects.for_organization(org)
        if email:
            matches = qs.filter(personal_email__iexact=email)
        elif first and last:
            matches = qs.filter(legal_first_name__iexact=first, last_name__iexact=last)
        else:
            return RowResult(
                0, "error", "Adult match requires email or first+last name."
            )
        if matches.count() != 1:
            return RowResult(0, "skip", "No unique matching adult found; skipped.")
        holder = matches.first()

    # object-level permission: background checks are sensitive
    if not can_user_write(ctx.user, "background_checks", holder, org=org):
        return RowResult(
            0,
            "error",
            "You do not have permission to update background checks for this person.",
        )

    type_name = _as_text(data.get("check_type"))
    ct = (
        BackgroundCheckType.objects.for_organization(org)
        .filter(name__iexact=type_name, is_active=True)
        .first()
    )
    if ct is None:
        # try contains unique
        matches = BackgroundCheckType.objects.for_organization(org).filter(
            name__icontains=type_name, is_active=True
        )
        if matches.count() == 1:
            ct = matches.first()
        else:
            return RowResult(
                0,
                "error",
                f"Clearance type '{type_name}' was not found for this organization.",
            )

    cleared = bool(data.get("cleared"))
    obtained_date = data.get("obtained_date")

    with transaction.atomic():
        lookup = {
            "organization": org,
            "check_type": ct,
            "student": holder if person_type == "student" else None,
            "adult": holder if person_type == "adult" else None,
        }
        existing = BackgroundCheck.objects.filter(**lookup).first()
        if existing is None:
            if not cleared and not obtained_date:
                return RowResult(0, "unchanged", "No clearance to record.")
            bc = BackgroundCheck(**lookup, cleared=cleared, obtained_date=obtained_date)
            try:
                bc.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if dry_run:
                return RowResult(0, "create", f"Would record {ct.name} for {holder}.")
            bc.save()
            return RowResult(0, "create", f"Recorded {ct.name} for {holder}.")

        if policy == POLICY_ADD_ONLY:
            return RowResult(
                0, "skip", f"{ct.name} already exists for {holder}; left unchanged."
            )

        changed = False
        # overwrite/fill: only set provided values
        if cleared is not None and existing.cleared != cleared:
            if policy == "overwrite" or (
                policy == "fill_blanks" and existing.cleared is False
            ):
                existing.cleared = cleared
                changed = True
        if obtained_date is not None and existing.obtained_date != obtained_date:
            if policy == "overwrite" or (
                policy == "fill_blanks" and existing.obtained_date is None
            ):
                existing.obtained_date = obtained_date
                changed = True
        if changed:
            try:
                existing.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if not dry_run:
                existing.save()
            return RowResult(0, "update", f"Updated {ct.name} for {holder}.")
        return RowResult(0, "unchanged", f"{ct.name} already up to date for {holder}.")


def background_check_spec():
    return ImportSpec(
        key="background_checks",
        label="Background Clearances",
        description="Record/update background clearance status and obtained date for matched students or adults. Only rows you are allowed to edit are applied.",
        permission="programs.view_student",  # actual per-object write enforced per row
        model_label="BackgroundCheck",
        fields=_background_check_fields(),
        match_fields=[
            ("name_dob", "Student name + DOB / Adult name + email"),
            ("org_account_id", "Student org account ID"),
        ],
        default_match="name_dob",
        commit_row=commit_background_check_row,
        preview_row=commit_background_check_row,
    )
