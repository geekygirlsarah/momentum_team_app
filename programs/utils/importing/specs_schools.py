from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import School, SchoolDistrict

from .framework import ImportField, _as_text
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult


def _school_fields():
    return [
        ImportField("name", "School name", required=True, aliases=["School"]),
        ImportField("district", "District", aliases=["School District"]),
        ImportField("street_address", "Street address", aliases=["Street", "Address"]),
        ImportField("city", "City"),
        ImportField("state", "State"),
        ImportField("zip_code", "ZIP code", aliases=["Zip", "Postal Code", "Zip Code"]),
    ]


def commit_school_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    name = _as_text(data.get("name"))
    if not name:
        return RowResult(0, "error", "School name is required.")
    district_name = _as_text(data.get("district"))

    with transaction.atomic():
        existing = (
            School.objects.for_organization(org)
            .filter(name__iexact=name)
            .order_by("pk")
        )
        if existing.count() > 1:
            return RowResult(
                0,
                "skip",
                f"Multiple schools named '{name}' exist; skipped to avoid updating the wrong record.",
            )
        school = existing.first()

        district = None
        if district_name:
            dqs = (
                SchoolDistrict.objects.for_organization(org)
                .filter(name__iexact=district_name)
                .order_by("pk")
            )
            if dqs.count() > 1:
                return RowResult(
                    0,
                    "skip",
                    f"Multiple districts named '{district_name}' exist; skipped.",
                )
            district = dqs.first()
            if district is None:
                district = SchoolDistrict(organization=org, name=district_name)
                if not dry_run:
                    district.save()

        if school is None:
            if not (
                ctx.user
                and (ctx.user.is_superuser or ctx.user.has_perm("programs.add_school"))
            ):
                return RowResult(
                    0, "error", "You do not have permission to add schools."
                )
            school = School(
                organization=org,
                name=name,
                district=district,
                street_address=_as_text(data.get("street_address")) or None,
                city=_as_text(data.get("city")) or None,
                state=_as_text(data.get("state")) or None,
                zip_code=_as_text(data.get("zip_code")) or None,
            )
            try:
                school.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if dry_run:
                return RowResult(0, "create", f"Would create school '{name}'.")
            school.save()
            return RowResult(0, "create", f"Created school '{name}'.")

        # existing
        if policy == POLICY_ADD_ONLY:
            # still may attach district only if missing? no - add only means don't touch existing
            return RowResult(
                0,
                "skip",
                f"Matched school '{school.name}'; existing record left unchanged.",
            )

        if not (
            ctx.user
            and (ctx.user.is_superuser or ctx.user.has_perm("programs.change_school"))
        ):
            return RowResult(
                0, "error", "You do not have permission to update existing schools."
            )

        changed = False
        updates = {
            "street_address": _as_text(data.get("street_address")) or None,
            "city": _as_text(data.get("city")) or None,
            "state": _as_text(data.get("state")) or None,
            "zip_code": _as_text(data.get("zip_code")) or None,
        }
        for field, value in updates.items():
            if value in ("", None):
                continue
            current = getattr(school, field)
            if policy == "fill_blanks":
                if current in ("", None) and current != value:
                    setattr(school, field, value)
                    changed = True
            elif policy == "overwrite":
                if current != value:
                    setattr(school, field, value)
                    changed = True
        if district is not None and school.district_id != district.pk:
            if policy == "overwrite" or (
                policy == "fill_blanks" and school.district_id is None
            ):
                school.district = district
                changed = True
        if changed:
            try:
                school.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if not dry_run:
                school.save()
            return RowResult(0, "update", f"Updated school '{school.name}'.")
        return RowResult(
            0, "unchanged", f"Matched school '{school.name}'; no changes needed."
        )


def school_spec():
    return ImportSpec(
        key="schools",
        label="Schools",
        description="Create or update schools and districts (scoped to your organization).",
        permission="programs.add_school",
        model_label="School",
        fields=_school_fields(),
        match_fields=[("name", "School name")],
        default_match="name",
        commit_row=commit_school_row,
        preview_row=commit_school_row,
    )
