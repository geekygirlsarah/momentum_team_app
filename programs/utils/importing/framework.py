"""Import wizard framework.

Design goals:
- one reusable upload -> map -> preview -> commit flow
- CSV only
- no templates / no schema changes
- per-row atomic writes, org-scoped lookups
- aggregate-only logging (no row PII / filenames)
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction

from organizations.models import UserOrganizationMembership
from programs.constants import RELATIONSHIP_CHOICES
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
from programs.utils.email_coordination import claim_profile_emails
from programs.utils.imports import row_raw, row_val, row_val_bool, row_val_date

logger = logging.getLogger("programs.imports")

MAX_IMPORT_ROWS = 500
MAX_IMPORT_COLUMNS = 120


def log_import(import_type, request, status, error_type="none", **counts):
    organization = getattr(request, "organization", None)
    logger.log(
        logging.ERROR if status == "failed" else logging.INFO,
        "import_type=%s organization_id=%s status=%s error_type=%s %s",
        import_type,
        getattr(organization, "pk", None),
        status,
        error_type,
        " ".join(f"{key}={value}" for key, value in sorted(counts.items())),
    )


def _error_type(error):
    for error_class in (
        UnicodeDecodeError,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        DatabaseError,
        ValidationError,
    ):
        if isinstance(error, error_class):
            return error_class.__name__
    return "OtherError"


def read_csv_upload(file_obj) -> tuple[list[str], list[dict[str, Any]]]:
    text = io.TextIOWrapper(file_obj, encoding="utf-8-sig", newline="")
    sample = text.read(8192)
    text.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(text, dialect=dialect)
    headers = [str(h).strip() for h in (reader.fieldnames or []) if str(h).strip()]
    if not headers:
        raise ValueError("The CSV file has no header row.")
    if len(headers) > MAX_IMPORT_COLUMNS:
        raise ValueError("The CSV file has too many columns.")
    rows = []
    for row in reader:
        cleaned = {}
        for key, value in row.items():
            if key is None:
                continue
            k = str(key).strip()
            if not k:
                continue
            cleaned[k] = value
        # keep fully empty rows? no - but preserve old behavior by representing them as empty rows
        rows.append(cleaned)
        if len(rows) > MAX_IMPORT_ROWS:
            raise ValueError(f"Please import at most {MAX_IMPORT_ROWS} rows at a time.")
    return headers, rows


def normalize_header(value: str) -> str:
    return "".join(ch for ch in str(value).lower().strip() if ch.isalnum())


def guess_mapping(headers: list[str], fields: list["ImportField"]) -> dict[str, str]:
    mapping = {}
    used = set()
    for header in headers:
        nh = normalize_header(header)
        match = ""
        for field_def in fields:
            if field_def.key in used:
                continue
            candidates = [field_def.label, field_def.key, *field_def.aliases]
            if nh and nh in {normalize_header(c) for c in candidates}:
                match = field_def.key
                break
        if match:
            mapping[header] = match
            used.add(match)
        else:
            mapping[header] = ""
    return mapping


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _parse_bool(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    v = row_val_bool({"v": value}, "v")
    if v is None:
        raw = str(value).strip().lower()
        if raw in {"yes", "y", "true", "1"}:
            return True
        if raw in {"no", "n", "false", "0"}:
            return False
        raise ValueError(f"Expected Yes/No but got '{value}'.")
    return v


def _parse_date(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    parsed = row_val_date({"v": value}, "v")
    if parsed is None:
        raise ValueError(f"Expected a date like YYYY-MM-DD but got '{value}'.")
    return parsed


def _parse_int(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    s = str(value).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    if not s.lstrip("-").isdigit():
        raise ValueError(f"Expected a whole number but got '{value}'.")
    return int(s)


def _parse_email(value):
    s = _as_text(value)
    return s.lower() if s else ""


@dataclass
class ImportField:
    key: str
    label: str
    required: bool = False
    aliases: list[str] = field(default_factory=list)
    parser: Callable[[Any], Any] = _as_text
    help_text: str = ""
    choices: list[tuple[str, str]] | None = None

    def parse(self, value):
        if self.parser is _as_text:
            val = _as_text(value)
            return val
        val = self.parser(value)
        return val
