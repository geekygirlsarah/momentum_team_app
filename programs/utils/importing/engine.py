from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction

from .framework import _as_text
from .spec import (
    POLICY_ADD_ONLY,
    POLICY_FILL_BLANKS,
    POLICY_OVERWRITE,
    ImportContext,
    RowResult,
)


def mapped_row(raw_row: dict[str, Any], mapping: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for header, field_key in mapping.items():
        if not field_key:
            continue
        if field_key in out:
            # first mapped value wins; keep deterministic
            continue
        out[field_key] = raw_row.get(header)
    return out


def parse_mapped_row(
    raw_row: dict[str, Any], mapping: dict[str, str], spec
) -> tuple[dict[str, Any], list[str]]:
    data: dict[str, Any] = {}
    errors: list[str] = []
    for header, field_key in mapping.items():
        if not field_key:
            continue
        field_def = spec.get_field(field_key)
        if not field_def:
            continue
        raw_value = raw_row.get(header)
        try:
            parsed = field_def.parse(raw_value)
        except Exception as e:
            errors.append(f"{field_def.label}: {e}")
            continue
        # don't overwrite with empty when multiple columns mapped oddly
        if field_key not in data or (
            data[field_key] in ("", None) and parsed not in ("", None)
        ):
            data[field_key] = parsed
    # required validation
    for field_def in spec.fields:
        if field_def.required:
            val = data.get(field_def.key)
            if (
                spec.key == "students"
                and field_def.key == "legal_first_name"
                and val in ("", None)
            ):
                val = data.get("preferred_first_name")
            if val in ("", None):
                errors.append(f"{field_def.label} is required.")
    return data, errors


def apply_update_policy(instance, updates: dict[str, Any], policy: str) -> list[str]:
    changed = []
    for field, value in updates.items():
        if value in ("", None):
            continue
        current = getattr(instance, field)
        # normalize comparison for strings
        if isinstance(current, str):
            current_cmp = current.strip()
        else:
            current_cmp = current
        if isinstance(value, str):
            value_cmp = value.strip()
        else:
            value_cmp = value
        if policy == POLICY_FILL_BLANKS:
            if current_cmp in ("", None):
                if current != value:
                    setattr(instance, field, value)
                    changed.append(field)
        elif policy == POLICY_OVERWRITE:
            if current != value:
                setattr(instance, field, value)
                changed.append(field)
        # ADD_ONLY should not call this
    return changed


def should_touch_existing(policy: str) -> bool:
    return policy in (POLICY_FILL_BLANKS, POLICY_OVERWRITE)


def summarize_rows(results: list[RowResult]) -> dict[str, int]:
    summary = {"create": 0, "update": 0, "skip": 0, "error": 0, "unchanged": 0}
    for r in results:
        if r.action in summary:
            summary[r.action] += 1
        else:
            summary[r.action] = summary.get(r.action, 0) + 1
    return summary
