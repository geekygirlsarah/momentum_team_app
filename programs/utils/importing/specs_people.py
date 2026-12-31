from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.constants import PHONE_TYPE_CHOICES
from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    Group,
    Program,
    RaceEthnicity,
    School,
    SchoolDistrict,
    Student,
    Team,
)
from programs.permission_views import can_user_write
from programs.utils.email_coordination import claim_profile_emails

from .engine import apply_update_policy, should_touch_existing
from .framework import ImportField, _as_text, _parse_bool, _parse_date, _parse_int
from .spec import POLICY_ADD_ONLY, ImportContext, ImportSpec, RowResult
from .specs_common import (
    _clean_str,
    _find_student,
    _name_key,
    _normalize_rel,
    _parse_choice,
    _parse_year,
)


def _student_fields():
    return [
        ImportField(
            "legal_first_name",
            "Legal first name",
            required=True,
            aliases=["First Name Legal", "Legal First"],
        ),
        ImportField(
            "preferred_first_name",
            "Preferred first name",
            aliases=["First Name", "Preferred First", "Preferred Name"],
        ),
        ImportField(
            "last_name", "Last name", required=True, aliases=["Surname", "Family Name"]
        ),
        ImportField("pronouns", "Pronouns"),
        ImportField(
            "date_of_birth",
            "Date of birth",
            aliases=["DOB", "Birthdate"],
            parser=_parse_date,
        ),
        ImportField("address", "Street address", aliases=["Address", "Street Address"]),
        ImportField("city", "City"),
        ImportField("state", "State"),
        ImportField("zip_code", "ZIP code", aliases=["Zip", "Postal Code", "Zip Code"]),
        ImportField(
            "phone_number",
            "Phone number",
            aliases=["Cell Phone", "Cell Phone Number", "Phone"],
        ),
        ImportField("personal_email", "Personal email", aliases=["Email"]),
        ImportField(
            "org_account_id",
            "Org account ID",
            aliases=["Andrew ID", "AndrewID", "Account ID", "org_id"],
        ),
        ImportField("org_email", "Org email", aliases=["Andrew Email"]),
        ImportField(
            "race_ethnicity",
            "Race / ethnicity",
            aliases=["Race/Ethnicity", "Race", "Ethnicity"],
        ),
        ImportField("tshirt_size", "T-shirt size", aliases=["Shirt Size"]),
        ImportField("seen_once", "Seen once", parser=_parse_bool),
        ImportField("on_discord", "On Discord", parser=_parse_bool),
        ImportField(
            "discord_handle", "Discord handle", aliases=["Discord", "Discord Username"]
        ),
        ImportField("school_name", "School", aliases=["School Name"]),
        ImportField("graduation_year", "Graduation year", parser=_parse_year),
        ImportField("graduated", "Graduated", aliases=["Active"], parser=_parse_bool),
        ImportField(
            "primary_parent_first_name",
            "Primary parent first name",
            aliases=["Primary First Name", "Primary First"],
        ),
        ImportField(
            "primary_parent_last_name",
            "Primary parent last name",
            aliases=["Primary Last Name", "Primary Last"],
        ),
        ImportField(
            "primary_parent_email",
            "Primary parent email",
            aliases=["Primary Email", "Primary E-mail", "Primary Email Address"],
        ),
        ImportField(
            "secondary_parent_first_name",
            "Secondary parent first name",
            aliases=["Secondary First Name", "Secondary First"],
        ),
        ImportField(
            "secondary_parent_last_name",
            "Secondary parent last name",
            aliases=["Secondary Last Name", "Secondary Last"],
        ),
        ImportField(
            "secondary_parent_email",
            "Secondary parent email",
            aliases=["Secondary Email", "Secondary E-mail", "Secondary Email Address"],
        ),
    ]


def _adult_fields(*, include_mentor_fields=False, include_parent_fields=False):
    fields = [
        ImportField(
            "legal_first_name",
            "Legal first name",
            required=True,
            aliases=["First Name", "First Name Legal", "Legal First"],
        ),
        ImportField(
            "preferred_first_name",
            "Preferred first name",
            aliases=["Preferred First", "Preferred First Name"],
        ),
        ImportField("last_name", "Last name", required=True),
        ImportField(
            "personal_email", "Personal email", aliases=["Email", "Email Address"]
        ),
        ImportField(
            "phone_number",
            "Phone number",
            aliases=["Cell Phone", "Cell Phone Number", "Phone"],
        ),
        ImportField(
            "phone_type",
            "Phone type",
            parser=lambda v: _parse_choice(v, PHONE_TYPE_CHOICES),
        ),
        ImportField("can_receive_texts", "Can receive texts", parser=_parse_bool),
        ImportField("address", "Street address", aliases=["Address"]),
        ImportField("city", "City"),
        ImportField("state", "State"),
        ImportField("zip_code", "ZIP code", aliases=["Zip", "Postal Code", "Zip Code"]),
    ]
    if include_mentor_fields:
        fields.extend(
            [
                ImportField(
                    "org_account_id",
                    "Org account ID",
                    aliases=["Andrew ID", "AndrewID", "Account ID"],
                ),
                ImportField("org_email", "Org email", aliases=["Andrew Email"]),
                ImportField("start_year", "Start year", parser=_parse_year),
            ]
        )
    return fields


def _upsert_adult(org, data, *, role_flag, policy, match_mode):
    first = _as_text(data.get("legal_first_name") or data.get("preferred_first_name"))
    preferred = _as_text(data.get("preferred_first_name"))
    last = _as_text(data.get("last_name"))
    if not first or not last:
        return RowResult(0, "error", "First and last name are required.")

    email = _as_text(data.get("personal_email")).lower() or None
    phone = _as_text(data.get("phone_number")) or None
    qs = Adult.objects.for_organization(org)
    existing = None
    ambiguous = None
    if email:
        matches = qs.filter(personal_email__iexact=email)
        if matches.count() == 1:
            existing = matches.first()
        elif matches.count() > 1:
            ambiguous = "email"
    # Fallback to name when email didn't find a match (common when existing record has no email yet).
    if existing is None and ambiguous is None and first and last:
        if (
            match_mode == "name"
            or not email
            or (email and not qs.filter(personal_email__iexact=email).exists())
        ):
            matches = qs.filter(legal_first_name__iexact=first, last_name__iexact=last)
            if matches.count() == 1:
                existing = matches.first()
            elif matches.count() > 1:
                ambiguous = "name"
    if ambiguous:
        return RowResult(
            0,
            "skip",
            f"Multiple existing adults match by {ambiguous}; skipped to avoid updating the wrong record.",
        )

    # Prevent cross-profile email conflicts (other adult/student in org)
    emails = [email, _as_text(data.get("org_email")).lower() or None]
    with transaction.atomic():
        claim_profile_emails(org, emails)
        if existing is None and email:
            existing_by_email = qs.filter(personal_email__iexact=email).first()
            if existing_by_email:
                if (
                    existing_by_email.legal_first_name.lower() != first.lower()
                    or existing_by_email.last_name.lower() != last.lower()
                ):
                    return RowResult(
                        0,
                        "skip",
                        "An existing adult already uses this email address; skipped to avoid merging different people.",
                    )
                existing = existing_by_email
        if existing is None:
            adult = Adult(
                organization=org,
                legal_first_name=first,
                preferred_first_name=preferred or None,
                last_name=last,
                personal_email=email,
                phone_number=phone,
                phone_type=_as_text(data.get("phone_type")) or "cell",
                can_receive_texts=(
                    bool(data.get("can_receive_texts"))
                    if data.get("can_receive_texts") is not None
                    else False
                ),
                address=_as_text(data.get("address")) or None,
                city=_as_text(data.get("city")) or None,
                state=_as_text(data.get("state")) or None,
                zip_code=_as_text(data.get("zip_code")) or None,
                org_account_id=_as_text(data.get("org_account_id")) or None,
                org_email=_as_text(data.get("org_email")).lower() or None,
                start_year=data.get("start_year"),
            )
            setattr(adult, role_flag, True)
            try:
                adult.full_clean()
            except ValidationError as e:
                return RowResult(
                    0,
                    "error",
                    (
                        "; ".join(
                            f"{k}: {', '.join(v)}" for k, v in e.message_dict.items()
                        )
                        if hasattr(e, "message_dict")
                        else str(e)
                    ),
                )
            adult.save()
            return RowResult(0, "create", f"Created {adult.display_name}.")

        adult = existing
        changed_fields = []
        if not getattr(adult, role_flag):
            setattr(adult, role_flag, True)
            changed_fields.append(role_flag)
        if policy == POLICY_ADD_ONLY:
            if changed_fields:
                adult.save(update_fields=changed_fields + ["updated_at"])
                return RowResult(
                    0, "update", f"Updated {adult.display_name} (role flag)."
                )
            return RowResult(
                0,
                "skip",
                f"Matched {adult.display_name}; existing record left unchanged.",
            )

        updates = {
            "preferred_first_name": preferred or None,
            "personal_email": email,
            "phone_number": phone,
            "phone_type": _as_text(data.get("phone_type")) or None,
            "address": _as_text(data.get("address")) or None,
            "city": _as_text(data.get("city")) or None,
            "state": _as_text(data.get("state")) or None,
            "zip_code": _as_text(data.get("zip_code")) or None,
            "org_account_id": _as_text(data.get("org_account_id")) or None,
            "org_email": _as_text(data.get("org_email")).lower() or None,
            "start_year": data.get("start_year"),
        }
        if data.get("can_receive_texts") is not None:
            updates["can_receive_texts"] = bool(data.get("can_receive_texts"))
        # never blank a name
        updates = {k: v for k, v in updates.items() if v not in ("", None)}
        changed_fields.extend(apply_update_policy(adult, updates, policy))
        if changed_fields:
            try:
                adult.full_clean()
            except ValidationError as e:
                return RowResult(
                    0,
                    "error",
                    (
                        "; ".join(
                            f"{k}: {', '.join(v)}" for k, v in e.message_dict.items()
                        )
                        if hasattr(e, "message_dict")
                        else str(e)
                    ),
                )
            adult.save()
            return RowResult(0, "update", f"Updated {adult.display_name}.")
        return RowResult(
            0, "unchanged", f"Matched {adult.display_name}; no changes needed."
        )
