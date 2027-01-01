from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.constants import TEAM_TYPES
from programs.models import Team

from .framework import ImportField, _as_text, _parse_int
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult


def _team_fields():
    return [
        ImportField(
            "team_type",
            "Team type",
            required=True,
            aliases=["Type"],
            choices=list(TEAM_TYPES),
        ),
        ImportField(
            "number",
            "Team number",
            required=True,
            parser=_parse_int,
            aliases=["Team #", "Number"],
        ),
        ImportField("name", "Team name", aliases=["Name"]),
        ImportField(
            "color", "Color (hex)", aliases=["Hex Color"], help_text="Example: #0055aa"
        ),
    ]


def commit_team_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    team_type = _as_text(data.get("team_type")).upper()
    valid = {k for k, _ in TEAM_TYPES}
    labels = {label.lower(): k for k, label in TEAM_TYPES}
    if team_type.lower() in labels:
        team_type = labels[team_type.lower()]
    if team_type not in valid:
        return RowResult(
            0, "error", f"Team type must be one of: {', '.join(sorted(valid))}."
        )
    number = data.get("number")
    if number is None:
        return RowResult(0, "error", "Team number is required.")
    name = _as_text(data.get("name")) or None
    color = _as_text(data.get("color")) or "#0000ff"
    if color and not color.startswith("#"):
        color = "#" + color
    with transaction.atomic():
        existing = (
            Team.objects.for_organization(org)
            .filter(team_type=team_type, number=number)
            .first()
        )
        if existing is None:
            team = Team(
                organization=org,
                team_type=team_type,
                number=number,
                name=name,
                color=color,
            )
            try:
                team.full_clean()
            except ValidationError as e:
                msg = (
                    "; ".join(f"{k}: {', '.join(v)}" for k, v in e.message_dict.items())
                    if hasattr(e, "message_dict")
                    else str(e)
                )
                return RowResult(0, "error", msg)
            if dry_run:
                return RowResult(
                    0, "create", f"Would create team {team_type} {number}."
                )
            team.save()
            return RowResult(0, "create", f"Created team {team_type} {number}.")
        if policy == POLICY_ADD_ONLY:
            return RowResult(
                0, "skip", f"Matched team {existing}; existing record left unchanged."
            )
        changed = False
        if (
            name not in ("", None)
            and existing.name != name
            and (policy == "overwrite" or not existing.name)
        ):
            existing.name = name
            changed = True
        if (
            _as_text(data.get("color"))
            and existing.color != color
            and (policy == "overwrite" or not existing.color)
        ):
            existing.color = color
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
            return RowResult(0, "update", f"Updated team {existing}.")
        return RowResult(0, "unchanged", f"Matched team {existing}; no changes needed.")


def team_spec():
    return ImportSpec(
        key="teams",
        label="Teams",
        description="Create or update team records for your organization.",
        permission="programs.change_team",  # conservative; LeadMentor path also grants
        model_label="Team",
        fields=_team_fields(),
        match_fields=[("type_number", "Team type + number")],
        default_match="type_number",
        commit_row=commit_team_row,
        preview_row=commit_team_row,
    )
