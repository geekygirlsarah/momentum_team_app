"""Import the shared NCES public or private school-location catalog from a CSV file.

This command is idempotent: rows are matched by NCESSCH or PPIN and updated in
place. It preserves leading zeroes by treating source identifiers as text.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from programs.models import NCESSchool

PUBLIC_REQUIRED_COLUMNS = {"NCESSCH", "LEAID", "NAME"}
PRIVATE_REQUIRED_COLUMNS = {"PPIN", "NAME"}
COUNTER_DISPLAY_ROWS = 400


@dataclass
class ImportCounters:
    rows_seen: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    invalid: int = 0
    duplicate_in_file: int = 0


def _clean_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clean_identifier(value) -> str:
    # Preserve leading zeroes; just trim surrounding whitespace.
    return _clean_text(value)


def _parse_decimal(value):
    text = _clean_text(value)
    if not text:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def _row_payload(row: dict[str, str], school_type: str) -> dict:
    ncessch = _clean_identifier(row.get("NCESSCH")) or None
    ppin = _clean_identifier(row.get("PPIN")) or None
    source_identifier = ncessch if school_type == NCESSchool.SchoolType.PUBLIC else ppin
    catalog_id = ""
    if source_identifier:
        catalog_id = (
            source_identifier
            if school_type == NCESSchool.SchoolType.PUBLIC
            else f"PPIN{source_identifier}"
        )
    return {
        "catalog_id": catalog_id,
        "ncessch": ncessch,
        "ppin": ppin,
        "school_type": school_type,
        "lea_id": _clean_identifier(row.get("LEAID")),
        "op_state_fips": _clean_identifier(row.get("OPSTFIPS")),
        "state_fips": _clean_identifier(row.get("STFIP")),
        "county_fips": _clean_identifier(row.get("CNTY")),
        "name": _clean_text(row.get("NAME")),
        "street": _clean_text(row.get("STREET")),
        "city": _clean_text(row.get("CITY")),
        "state": _clean_text(row.get("STATE")).upper(),
        "zip_code": _clean_text(row.get("ZIP")),
        "county_name": _clean_text(row.get("NMCNTY")),
        "locale_code": _clean_text(row.get("LOCALE")),
        "cbsa_code": _clean_identifier(row.get("CBSA")),
        "cbsa_name": _clean_text(row.get("NMCBSA")),
        "cbsa_type": _clean_identifier(row.get("CBSATYPE")),
        "csa_code": _clean_identifier(row.get("CSA")),
        "csa_name": _clean_text(row.get("NMCSA")),
        "congressional_district": _clean_identifier(row.get("CD")),
        "state_legislative_district_lower": _clean_identifier(row.get("SLDL")),
        "state_legislative_district_upper": _clean_identifier(row.get("SLDU")),
        "latitude": _parse_decimal(row.get("LAT")),
        "longitude": _parse_decimal(row.get("LON")),
        "source_school_year": _clean_text(row.get("SCHOOLYEAR")),
    }


class Command(BaseCommand):
    help = (
        "Import/update the shared NCES school catalog from school_locations CSV. "
        "Dry-run by default; pass --commit to write changes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            required=True,
            help="Path to the NCES school_locations CSV file.",
        )
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Write changes to the database. Without this flag the command previews only.",
        )
        parser.add_argument(
            "--source-year",
            default="",
            help=(
                "Optional source school year to store when the CSV row does not include "
                "SCHOOLYEAR (example: 2024-2025)."
            ),
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Optional max number of data rows to process (0 = all).",
        )

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(f"CSV file not found: {path}")

        commit = bool(options["commit"])
        source_year_override = _clean_text(options.get("source_year"))
        limit = int(options.get("limit") or 0)
        if limit < 0:
            raise CommandError("--limit must be 0 or greater.")

        counters = ImportCounters()
        seen_ids: set[str] = set()
        invalid_examples: list[str] = []
        duplicate_examples: list[str] = []

        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            headers = {h for h in (reader.fieldnames or []) if h}
            if "PPIN" in headers and not ({"NCESSCH", "LEAID"} & headers):
                school_type = NCESSchool.SchoolType.PRIVATE
                required_columns = PRIVATE_REQUIRED_COLUMNS
            elif "PPIN" not in headers:
                school_type = NCESSchool.SchoolType.PUBLIC
                required_columns = PUBLIC_REQUIRED_COLUMNS
            else:
                raise CommandError(
                    "CSV cannot mix private PPIN identifiers with public "
                    "NCESSCH/LEAID identifiers."
                )
            missing = sorted(required_columns - headers)
            if missing:
                raise CommandError(
                    "CSV is missing required columns: " + ", ".join(missing)
                )

            rows = self._iter_rows(reader, limit=limit)
            if commit:
                with transaction.atomic():
                    self._process_rows(
                        rows,
                        counters,
                        seen_ids,
                        invalid_examples,
                        duplicate_examples,
                        source_year_override,
                        school_type,
                        commit=True,
                    )
            else:
                # Preview mode: no DB writes.
                self._process_rows(
                    rows,
                    counters,
                    seen_ids,
                    invalid_examples,
                    duplicate_examples,
                    source_year_override,
                    school_type,
                    commit=False,
                )

        mode = "COMMIT" if commit else "DRY RUN"
        self.stdout.write(f"NCES school import ({mode})")
        self.stdout.write(f"  file: {path}")
        self.stdout.write(f"  rows seen: {counters.rows_seen}")
        self.stdout.write(f"  created: {counters.created}")
        self.stdout.write(f"  updated: {counters.updated}")
        self.stdout.write(f"  unchanged: {counters.unchanged}")
        self.stdout.write(f"  invalid: {counters.invalid}")
        self.stdout.write(
            f"  duplicate school identifier in file: {counters.duplicate_in_file}"
        )

        for label, examples in (
            ("Invalid row examples", invalid_examples),
            ("Duplicate row examples", duplicate_examples),
        ):
            if examples:
                self.stdout.write(f"  {label}:")
                for example in examples[:10]:
                    self.stdout.write(f"    - {example}")

        if not commit:
            self.stdout.write(self.style.WARNING("No changes written (dry run)."))
        else:
            self.stdout.write(self.style.SUCCESS("NCES school import complete."))

    def _iter_rows(self, reader, *, limit: int):
        for index, row in enumerate(reader, start=2):  # header is line 1
            yield index, row
            if limit and index - 1 >= limit:
                return

    def _process_rows(
        self,
        rows,
        counters: ImportCounters,
        seen_ids: set[str],
        invalid_examples: list[str],
        duplicate_examples: list[str],
        source_year_override: str,
        school_type: str,
        *,
        commit: bool,
    ) -> None:
        for line_number, row in rows:
            counters.rows_seen += 1
            payload = _row_payload(row, school_type)
            if not payload["source_school_year"] and source_year_override:
                payload["source_school_year"] = source_year_override

            problem = self._validate_payload(payload)
            if problem:
                counters.invalid += 1
                if len(invalid_examples) < 10:
                    invalid_examples.append(f"line {line_number}: {problem}")
                self._write_progress(counters, line_number, payload, commit=commit)
                continue

            catalog_id = payload["catalog_id"]
            if catalog_id in seen_ids:
                counters.duplicate_in_file += 1
                if len(duplicate_examples) < 10:
                    duplicate_examples.append(
                        f"line {line_number}: duplicate catalog identifier "
                        f"{catalog_id}"
                    )
                self._write_progress(counters, line_number, payload, commit=commit)
                continue
            seen_ids.add(catalog_id)

            existing = NCESSchool.objects.filter(pk=catalog_id).first()
            if existing is None:
                counters.created += 1
                if commit:
                    NCESSchool.objects.create(**payload)
                self._write_progress(counters, line_number, payload, commit=commit)
                continue

            changed_fields = []
            for field, value in payload.items():
                if getattr(existing, field) != value:
                    changed_fields.append(field)
                    if commit:
                        setattr(existing, field, value)

            if changed_fields:
                counters.updated += 1
                if commit:
                    existing.save(update_fields=changed_fields)
            else:
                counters.unchanged += 1
            self._write_progress(counters, line_number, payload, commit=commit)

    def _write_progress(
        self, counters: ImportCounters, line_number: int, payload: dict, *, commit: bool
    ) -> None:
        if counters.rows_seen % COUNTER_DISPLAY_ROWS:
            return

        mode = "commit" if commit else "dry run"
        school_name = " ".join(payload["name"].split())
        self.stdout.write(
            f"Progress ({mode}): processed {counters.rows_seen} rows through CSV "
            f"line {line_number}; last school: {school_name!r} "
            f"(catalog ID {payload['catalog_id'] or 'invalid'}). "
            f"New: {counters.created}; updated: {counters.updated}; "
            f"unchanged: {counters.unchanged}; invalid: {counters.invalid}; "
            f"duplicates: {counters.duplicate_in_file}."
        )

    @staticmethod
    def _validate_payload(payload: dict) -> str:
        ncessch = payload["ncessch"]
        lea_id = payload["lea_id"]
        ppin = payload["ppin"]
        name = payload["name"]
        state = payload["state"]

        if payload["school_type"] == NCESSchool.SchoolType.PUBLIC:
            if not ncessch:
                return "missing NCESSCH"
            if not ncessch.isdigit():
                return f"NCESSCH must be digits (got {ncessch!r})"
            if len(ncessch) > 12:
                return f"NCESSCH too long ({len(ncessch)} chars)"
            if not lea_id:
                return "missing LEAID"
            if not lea_id.isdigit():
                return f"LEAID must be digits (got {lea_id!r})"
            if len(lea_id) > 7:
                return f"LEAID too long ({len(lea_id)} chars)"
        else:
            if not ppin:
                return "missing PPIN"
            if not ppin.isascii() or not ppin.isalnum():
                return f"PPIN must be alphanumeric (got {ppin!r})"
            if len(ppin) > 8:
                return f"PPIN too long ({len(ppin)} chars)"
        if not name:
            return "missing NAME"
        state_max_length = (
            2 if payload["school_type"] == NCESSchool.SchoolType.PUBLIC else 8
        )
        if state and len(state) > state_max_length:
            return f"STATE too long ({len(state)} chars; max {state_max_length})"
        if (
            state
            and payload["school_type"] == NCESSchool.SchoolType.PUBLIC
            and len(state) != state_max_length
        ):
            return f"STATE must be 2 letters (got {state!r})"
        lat = payload["latitude"]
        lon = payload["longitude"]
        if lat is not None and not (Decimal("-90") <= lat <= Decimal("90")):
            return f"LAT out of range ({lat})"
        if lon is not None and not (Decimal("-180") <= lon <= Decimal("180")):
            return f"LON out of range ({lon})"
        return ""
