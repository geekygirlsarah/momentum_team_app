from __future__ import annotations

import csv
import tempfile
from decimal import Decimal
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from programs.models import NCESSchool


class ImportNCESSchoolsCommandTests(TestCase):
    def _write_csv(self, rows, *, fieldnames=None):
        fieldnames = fieldnames or [
            "NCESSCH",
            "LEAID",
            "NAME",
            "STREET",
            "CITY",
            "STATE",
            "ZIP",
            "NMCNTY",
            "LOCALE",
            "LAT",
            "LON",
            "SCHOOLYEAR",
        ]
        handle = tempfile.NamedTemporaryFile(
            "w", newline="", suffix=".csv", delete=False, encoding="utf-8-sig"
        )
        path = Path(handle.name)
        with handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_dry_run_does_not_write_rows(self):
        path = self._write_csv(
            [
                {
                    "NCESSCH": "010000500870",
                    "LEAID": "0100005",
                    "NAME": "Albertville Middle School",
                    "STREET": "600 E Alabama Ave",
                    "CITY": "Albertville",
                    "STATE": "AL",
                    "ZIP": "35950",
                    "NMCNTY": "Marshall County",
                    "LOCALE": "32",
                    "LAT": "34.2602",
                    "LON": "-86.2062",
                    "SCHOOLYEAR": "2024-2025",
                }
            ]
        )

        out = self._call(path)

        self.assertIn("DRY RUN", out)
        self.assertIn("created: 1", out)
        self.assertEqual(NCESSchool.objects.count(), 0)

    def test_commit_import_preserves_leading_zeroes_and_is_idempotent(self):
        row = {
            "NCESSCH": "010000500870",
            "LEAID": "0100005",
            "NAME": "Albertville Middle School",
            "STREET": "600 E Alabama Ave",
            "CITY": "Albertville",
            "STATE": "AL",
            "ZIP": "35950",
            "NMCNTY": "Marshall County",
            "LOCALE": "32",
            "LAT": "34.2602",
            "LON": "-86.2062",
            "SCHOOLYEAR": "2024-2025",
        }
        path = self._write_csv([row])

        out = self._call(path, "--commit")
        self.assertIn("created: 1", out)
        school = NCESSchool.objects.get()
        self.assertEqual(school.ncessch, "010000500870")
        self.assertEqual(school.lea_id, "0100005")
        self.assertEqual(school.name, "Albertville Middle School")
        self.assertEqual(school.state, "AL")
        self.assertEqual(school.county_name, "Marshall County")
        self.assertEqual(school.latitude, Decimal("34.2602"))
        self.assertEqual(school.longitude, Decimal("-86.2062"))
        self.assertEqual(school.source_school_year, "2024-2025")

        # Repeat import: unchanged, no duplicate row.
        out = self._call(path, "--commit")
        self.assertIn("created: 0", out)
        self.assertIn("unchanged: 1", out)
        self.assertEqual(NCESSchool.objects.count(), 1)

        # Changed row updates in place.
        row["NAME"] = "Albertville Middle School Updated"
        row["CITY"] = "Albertville "
        path2 = self._write_csv([row])
        out = self._call(path2, "--commit")
        self.assertIn("updated: 1", out)
        school.refresh_from_db()
        self.assertEqual(school.name, "Albertville Middle School Updated")
        self.assertEqual(school.ncessch, "010000500870")

    def test_reports_invalid_and_duplicate_rows_without_guessing(self):
        path = self._write_csv(
            [
                {
                    "NCESSCH": "010000500870",
                    "LEAID": "0100005",
                    "NAME": "Valid School",
                    "STREET": "",
                    "CITY": "Albertville",
                    "STATE": "AL",
                    "ZIP": "35950",
                    "NMCNTY": "Marshall County",
                    "LOCALE": "32",
                    "LAT": "34.2602",
                    "LON": "-86.2062",
                    "SCHOOLYEAR": "2024-2025",
                },
                {  # duplicate NCESSCH in same file
                    "NCESSCH": "010000500870",
                    "LEAID": "0100005",
                    "NAME": "Duplicate School",
                    "STREET": "",
                    "CITY": "Albertville",
                    "STATE": "AL",
                    "ZIP": "35950",
                    "NMCNTY": "Marshall County",
                    "LOCALE": "32",
                    "LAT": "34.2602",
                    "LON": "-86.2062",
                    "SCHOOLYEAR": "2024-2025",
                },
                {  # invalid: missing NCESSCH
                    "NCESSCH": "",
                    "LEAID": "0100005",
                    "NAME": "Missing ID",
                    "STREET": "",
                    "CITY": "",
                    "STATE": "AL",
                    "ZIP": "",
                    "NMCNTY": "",
                    "LOCALE": "",
                    "LAT": "",
                    "LON": "",
                    "SCHOOLYEAR": "2024-2025",
                },
                {  # invalid: bad state
                    "NCESSCH": "010000500871",
                    "LEAID": "0100005",
                    "NAME": "Bad State",
                    "STREET": "",
                    "CITY": "",
                    "STATE": "ALA",
                    "ZIP": "",
                    "NMCNTY": "",
                    "LOCALE": "",
                    "LAT": "",
                    "LON": "",
                    "SCHOOLYEAR": "2024-2025",
                },
            ]
        )

        out = self._call(path, "--commit")

        self.assertIn("created: 1", out)
        self.assertIn("invalid: 2", out)
        self.assertIn("duplicate NCESSCH in file: 1", out)
        self.assertEqual(NCESSchool.objects.count(), 1)
        self.assertTrue(NCESSchool.objects.filter(pk="010000500870").exists())
        self.assertFalse(NCESSchool.objects.filter(pk="010000500871").exists())

    def test_missing_required_columns_fails_fast(self):
        path = self._write_csv(
            [{"NAME": "No IDs"}],
            fieldnames=["NAME", "CITY"],
        )

        with self.assertRaisesMessage(CommandError, "missing required columns"):
            self._call(path)

    def test_file_argument_is_required(self):
        from io import StringIO

        with self.assertRaisesMessage(CommandError, "--file"):
            call_command("import_nces_schools", stdout=StringIO())

    def test_reports_progress_every_50_rows(self):
        rows = [
            {
                "NCESSCH": f"{index:012d}",
                "LEAID": "0100005",
                "NAME": f"School {index}",
                "STATE": "AL",
            }
            for index in range(1, 52)
        ]
        path = self._write_csv(rows)

        out = self._call(path)

        self.assertIn("Progress (dry run): processed 50 rows", out)
        self.assertIn("through CSV line 51", out)
        self.assertIn("last school: 'School 50' (NCESSCH 000000000050)", out)
        self.assertIn("created: 51", out)

    def test_source_year_override_used_when_row_missing_year(self):
        path = self._write_csv(
            [
                {
                    "NCESSCH": "010000500870",
                    "LEAID": "0100005",
                    "NAME": "Albertville Middle School",
                    "STREET": "",
                    "CITY": "Albertville",
                    "STATE": "AL",
                    "ZIP": "35950",
                    "NMCNTY": "",
                    "LOCALE": "",
                    "LAT": "",
                    "LON": "",
                    "SCHOOLYEAR": "",
                }
            ]
        )

        self._call(path, "--commit", "--source-year", "2024-2025")
        self.assertEqual(NCESSchool.objects.get().source_school_year, "2024-2025")

    @staticmethod
    def _call(path, *args):
        from io import StringIO

        out = StringIO()
        call_command("import_nces_schools", "--file", str(path), *args, stdout=out)
        return out.getvalue()
