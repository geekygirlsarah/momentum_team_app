from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from django.db import transaction

from .framework import ImportField, _as_text, _parse_bool, _parse_date, _parse_int

POLICY_ADD_ONLY = "add_only"
POLICY_FILL_BLANKS = "fill_blanks"
POLICY_OVERWRITE = "overwrite"

UPDATE_POLICIES = [
    (
        POLICY_ADD_ONLY,
        "Only add new records",
        "Create new records when no match is found. Existing matched records are left unchanged.",
    ),
    (
        POLICY_FILL_BLANKS,
        "Fill blanks only (keep existing values)",
        "Create new records, and for matches only fill fields that are currently blank in the system. Existing non-empty values are kept.",
    ),
    (
        POLICY_OVERWRITE,
        "Replace existing values from file",
        "Create new records, and for matches replace mapped fields with values from the file. Blank cells in the file do not erase existing system values.",
    ),
]


@dataclass
class ImportContext:
    organization: Any
    user: Any
    request: Any = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class RowResult:
    row_number: int
    action: str  # create/update/skip/error
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImportSpec:
    key: str
    label: str
    description: str
    permission: str
    model_label: str
    fields: list[ImportField]
    match_fields: list[tuple[str, str]]  # (key, label)
    default_match: str
    supports_update_policy: bool = True
    default_policy: str = POLICY_ADD_ONLY
    commit_row: (
        Callable[[dict[str, Any], ImportContext, str, bool], RowResult] | None
    ) = None
    preview_row: (
        Callable[[dict[str, Any], ImportContext, str, bool], RowResult] | None
    ) = None
    template_fields: list[str] = field(default_factory=list)
    extra_options: list[dict[str, Any]] = field(default_factory=list)

    def get_field(self, key: str) -> ImportField | None:
        for f in self.fields:
            if f.key == key:
                return f
        return None
