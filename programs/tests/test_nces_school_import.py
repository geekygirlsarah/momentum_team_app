from __future__ import annotations

import csv
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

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
            "OPSTFIPS",
            "STFIP",
            "CNTY",
            "NMCNTY",
            "LOCALE",
            "CBSA",
            "NMCBSA",
            "CBSATYPE",
            "CSA",
            "NMCSA",
            "CD",
            "SLDL",
            "SLDU",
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
                    "OPSTFIPS": "01",
                    "STFIP": "01",
                    "CNTY": "095",
                    "NMCNTY": "Marshall County",
                    "LOCALE": "32",
                    "CBSA": "10700",
                    "NMCBSA": "Albertville, AL",
                    "CBSATYPE": "M",
                    "CSA": "290",
                    "NMCSA": "Huntsville-Decatur-Albertville, AL",
                    "CD": "005",
                    "SLDL": "01001",
                    "SLDU": "01001",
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
            "OPSTFIPS": "01",
            "STFIP": "01",
            "CNTY": "095",
            "NMCNTY": "Marshall County",
            "LOCALE": "32",
            "CBSA": "10700",
            "NMCBSA": "Albertville, AL",
            "CBSATYPE": "M",
            "CSA": "290",
            "NMCSA": "Huntsville-Decatur-Albertville, AL",
            "CD": "005",
            "SLDL": "01001",
            "SLDU": "01001",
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
        self.assertEqual(school.school_type, NCESSchool.SchoolType.PUBLIC)
        self.assertEqual(school.op_state_fips, "01")
        self.assertEqual(school.state_fips, "01")
        self.assertEqual(school.county_fips, "095")
        self.assertEqual(school.state, "AL")
        self.assertEqual(school.county_name, "Marshall County")
        self.assertEqual(school.cbsa_code, "10700")
        self.assertEqual(school.cbsa_name, "Albertville, AL")
        self.assertEqual(school.cbsa_type, "M")
        self.assertEqual(school.csa_code, "290")
        self.assertEqual(school.csa_name, "Huntsville-Decatur-Albertville, AL")
        self.assertEqual(school.congressional_district, "005")
        self.assertEqual(school.state_legislative_district_lower, "01001")
        self.assertEqual(school.state_legislative_district_upper, "01001")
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

    def test_public_reimport_populates_ncessch_for_existing_catalog_rows(self):
        NCESSchool.objects.create(
            catalog_id="010000500870",
            name="Legacy catalog row",
        )
        path = self._write_csv(
            [
                {
                    "NCESSCH": "010000500870",
                    "LEAID": "0100005",
                    "NAME": "Albertville Middle School",
                    "STATE": "AL",
                }
            ]
        )

        out = self._call(path, "--commit")

        school = NCESSchool.objects.get()
        self.assertIn("updated: 1", out)
        self.assertEqual(school.catalog_id, "010000500870")
        self.assertEqual(school.ncessch, "010000500870")
        self.assertEqual(school.school_type, NCESSchool.SchoolType.PUBLIC)

    def test_imports_private_schools_using_ppin_and_preserves_leading_zeroes(self):
        path = self._write_csv(
            [
                {
                    "PPIN": "00000033",
                    "NAME": "Private Academy",
                    "STREET": "S" * 80,
                    "CITY": "C" * 70,
                    "STATE": "District",
                    "ZIP": "12345678",
                    "STFIP": "72",
                    "CNTY": "00001",
                    "NMCNTY": "Allegheny County",
                    "LOCALE": "13",
                    "CBSA": "12345",
                    "NMCBSA": "N" * 100,
                    "CBSATYPE": "M",
                    "CSA": "123",
                    "NMCSA": "A" * 100,
                    "CD": "0001",
                    "SLDL": "00001",
                    "SLDU": "00001",
                    "LAT": "40.4406",
                    "LON": "-79.9959",
                    "SCHOOLYEAR": "2023-2024",
                }
            ],
            fieldnames=[
                "PPIN",
                "NAME",
                "STREET",
                "CITY",
                "STATE",
                "ZIP",
                "STFIP",
                "CNTY",
                "NMCNTY",
                "LOCALE",
                "CBSA",
                "NMCBSA",
                "CBSATYPE",
                "CSA",
                "NMCSA",
                "CD",
                "SLDL",
                "SLDU",
                "LAT",
                "LON",
                "SCHOOLYEAR",
            ],
        )

        out = self._call(path, "--commit")

        self.assertIn("created: 1", out)
        school = NCESSchool.objects.get()
        self.assertEqual(school.catalog_id, "PPIN00000033")
        self.assertEqual(school.ppin, "00000033")
        self.assertIsNone(school.ncessch)
        self.assertEqual(school.lea_id, "")
        self.assertEqual(school.school_type, NCESSchool.SchoolType.PRIVATE)
        self.assertEqual(school.source_school_year, "2023-2024")
        self.assertEqual(len(school.street), 80)
        self.assertEqual(len(school.city), 70)
        self.assertEqual(school.state, "DISTRICT")
        self.assertEqual(school.zip_code, "12345678")
        self.assertEqual(school.state_fips, "72")
        self.assertEqual(school.county_fips, "00001")
        self.assertEqual(school.cbsa_name, "N" * 100)
        self.assertEqual(school.csa_name, "A" * 100)

        out = self._call(path, "--commit")
        self.assertIn("created: 0", out)
        self.assertIn("unchanged: 1", out)
        self.assertEqual(NCESSchool.objects.count(), 1)

    def test_imports_alphanumeric_ppin_without_changing_identifier(self):
        path = self._write_csv(
            [{"PPIN": "A0100026", "NAME": "Private Academy"}],
            fieldnames=["PPIN", "NAME"],
        )

        preview = self._call(path)
        self.assertIn("created: 1", preview)
        self.assertFalse(NCESSchool.objects.exists())

        out = self._call(path, "--commit")
        self.assertIn("created: 1", out)
        school = NCESSchool.objects.get(pk="PPINA0100026")
        self.assertEqual(school.ppin, "A0100026")
        self.assertIsNone(school.ncessch)

        out = self._call(path, "--commit")
        self.assertIn("unchanged: 1", out)
        self.assertEqual(NCESSchool.objects.count(), 1)

    def test_reports_invalid_private_identifiers(self):
        path = self._write_csv(
            [
                {"PPIN": "", "NAME": "Missing ID"},
                {"PPIN": "A01000260", "NAME": "Long ID"},
                {"PPIN": "A010-026", "NAME": "Invalid characters"},
            ],
            fieldnames=["PPIN", "NAME"],
        )

        out = self._call(path, "--commit")
        self.assertIn("invalid: 3", out)
        self.assertIn("missing PPIN", out)
        self.assertIn("PPIN too long", out)
        self.assertIn("PPIN must be alphanumeric", out)
        self.assertFalse(NCESSchool.objects.exists())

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
        self.assertIn("duplicate school identifier in file: 1", out)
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

    def test_reports_progress_at_each_interval(self):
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

        with patch(
            "programs.management.commands.import_nces_schools.COUNTER_DISPLAY_ROWS",
            50,
        ):
            out = self._call(path)

        self.assertIn("Progress (dry run): processed 50 rows", out)
        self.assertIn("through CSV line 51", out)
        self.assertIn("last school: 'School 50' (catalog ID 000000000050)", out)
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
