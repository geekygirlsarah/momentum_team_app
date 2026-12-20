"""Tests for shared spreadsheet generation utilities."""

import csv
from io import BytesIO, StringIO

from django.test import SimpleTestCase
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

from programs.utils.spreadsheets import export_csv_response, export_xlsx_response


class SpreadsheetExportTests(SimpleTestCase):
    def test_export_csv_response(self):
        headers = ["Name", "Role", "Active"]
        rows = [
            ["Alice Smith", "Student", True],
            ["Bob Jones", "Mentor", False],
        ]
        response = export_csv_response("test_export.csv", headers, rows)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="test_export.csv"',
        )

        content = response.content.decode("utf-8")
        reader = list(csv.reader(content.splitlines()))
        self.assertEqual(reader[0], ["Name", "Role", "Active"])
        self.assertEqual(reader[1], ["Alice Smith", "Student", "True"])
        self.assertEqual(reader[2], ["Bob Jones", "Mentor", "False"])

    def test_formula_prefixes_are_neutralized_in_csv_and_xlsx(self):
        formula_values = [
            "=1+1",
            "+SUM(A1:A2)",
            "-1+2",
            "@SUM(A1:A2)",
            "\t=1+1",
            "\r=1+1",
        ]
        headers = ["=Input"]
        rows = [[value] for value in formula_values] + [[-12.5]]

        csv_response = export_csv_response("formulas.csv", headers, rows)
        csv_rows = list(
            csv.reader(StringIO(csv_response.content.decode("utf-8"), newline=""))
        )
        self.assertEqual(csv_rows[0], ["'=Input"])
        self.assertEqual(csv_rows[1:-1], [[f"'{value}"] for value in formula_values])
        self.assertEqual(csv_rows[-1], ["-12.5"])

        xlsx_response = export_xlsx_response("formulas.xlsx", headers, rows)
        worksheet = load_workbook(
            BytesIO(xlsx_response.content), data_only=False
        ).active
        self.assertEqual(worksheet[1][0].value, "'=Input")
        self.assertEqual(
            [worksheet.cell(row=index, column=1).value for index in range(2, 8)],
            [f"'{value}" for value in formula_values],
        )
        self.assertEqual(worksheet[8][0].value, -12.5)
        self.assertEqual(worksheet[2][0].data_type, "s")

    def test_export_xlsx_response_default_styling(self):
        headers = ["Item", "Qty", "Price"]
        rows = [
            ["Robotics Kit", 2, 49.99],
            ["Screws", 100, 0.05],
        ]
        response = export_xlsx_response(
            "inventory.xlsx", headers, rows, sheet_title="Inventory"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="inventory.xlsx"',
        )

        wb = load_workbook(BytesIO(response.content))
        self.assertIn("Inventory", wb.sheetnames)
        ws = wb["Inventory"]

        cell_headers = [c.value for c in ws[1]]
        self.assertEqual(cell_headers, ["Item", "Qty", "Price"])

        row_1 = [c.value for c in ws[2]]
        self.assertEqual(row_1, ["Robotics Kit", 2, 49.99])
        row_2 = [c.value for c in ws[3]]
        self.assertEqual(row_2, ["Screws", 100, 0.05])

    def test_export_xlsx_response_custom_styling(self):
        headers = ["Header 1", "Header 2"]
        rows = [["Val 1", "Val 2"]]
        custom_font = Font(name="Calibri", size=12, bold=True, color="FFFFFF")
        custom_fill = PatternFill("solid", fgColor="003366")

        response = export_xlsx_response(
            "custom.xlsx",
            headers,
            rows,
            sheet_title="CustomSheet",
            header_font=custom_font,
            header_fill=custom_fill,
        )

        wb = load_workbook(BytesIO(response.content))
        ws = wb["CustomSheet"]
        self.assertEqual(ws["A1"].font.bold, True)
        self.assertEqual(ws["A1"].fill.fill_type, "solid")
