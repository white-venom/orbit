"""The streaming Excel writer of the work-hours and app-usage files (app/reports.py XlsxStream): the same look as the
openpyxl sheets (bold filled header, frozen, filter, formats, widths), text never a formula, valid package parts."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from xml.etree import ElementTree

from openpyxl import load_workbook

from app.reports import DATE_FMT, DATETIME_FMT, HOURS_FMT, TIME_FMT, Col, XlsxStream

COLS = [
    Col("Date", 13, DATE_FMT),
    Col("User"),
    Col("First (IST)", 20, TIME_FMT),
    Col("Hours", 10, HOURS_FMT),
    Col("Minutes", 10, "0"),
    Col("PCs"),
]
ROWS = [
    (date(2026, 9, 29), "ramesh", datetime(2026, 9, 29, 4, 0, tzinfo=UTC), 7.25, 435, ["PC1", "PC2"]),
    (date(2026, 9, 28), '=HYPERLINK("http://x")\x07', None, 0.5, 30, []),
    (date(2026, 9, 28), "#N/A", None, None, 0, ["A & B <x>"]),
    (date(2026, 9, 27), " lead and trail ", None, 1.0, None, ["x" * 80]),
]


def _book() -> bytes:
    book = XlsxStream()
    book.table("Daily", COLS, ROWS, lambda r: r)
    book.table("Empty one", [Col("A"), Col("B")], [], lambda r: r)
    book.key_values(
        "About",
        "Orbit test report",
        [("Generated", datetime(2026, 10, 4, 6, 0, tzinfo=UTC)), ("Rows", 4), ("By", "=me")],
    )
    return book.to_bytes()


def test_values_formats_and_text_cells() -> None:
    wb = load_workbook(io.BytesIO(_book()))
    assert wb.sheetnames == ["Daily", "Empty one", "About"] and wb.active.title == "Daily"
    ws = wb["Daily"]
    assert [c.value for c in ws[1]] == ["Date", "User", "First (IST)", "Hours", "Minutes", "PCs"]
    head = ws["A1"]
    assert head.font.b and head.fill.fgColor.rgb.endswith("EEF1F5") and head.alignment.vertical == "center"
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:F5" and ws.max_row == 5

    first = [c.value for c in ws[2]]
    assert first[:5] == [datetime(2026, 9, 29), "ramesh", datetime(2026, 9, 29, 9, 30), 7.25, 435]  # IST time
    assert first[5] == "PC1, PC2"
    assert [ws.cell(2, i).number_format for i in (1, 3, 4, 5)] == [DATE_FMT, TIME_FMT, HOURS_FMT, "0"]
    # Text stays text: no formula, no error value; control characters dropped; spaces kept.
    assert ws["B3"].value == '=HYPERLINK("http://x")' and ws["B3"].data_type == "s"
    assert ws["B4"].value == "#N/A" and ws["B4"].data_type == "s"
    assert ws["F4"].value == "A & B <x>" and ws["B5"].value == " lead and trail "
    assert ws["C3"].value is None and ws["F3"].value is None and ws["E5"].value is None

    # Widths: fixed ones as given, the others fitted to the content (12..48, text counted up to 60): column B's
    # longest text has 23 characters as sent (the dropped control character counts) + 2.
    widths = {k: v.width for k, v in ws.column_dimensions.items()}
    assert widths["A"] == 13 and widths["C"] == 20 and widths["B"] == 25 and widths["F"] == 48

    empty = wb["Empty one"]
    assert [c.value for c in empty[1]] == ["A", "B"] and empty.auto_filter.ref == "A1:B2" and empty.max_row == 1

    about = wb["About"]
    assert about["A1"].value == "Orbit test report" and about["A1"].font.b and about["A1"].font.sz == 14
    assert about["A3"].value == "Generated" and about["A3"].font.b
    assert about["B3"].value == datetime(2026, 10, 4, 11, 30) and about["B3"].number_format == DATETIME_FMT
    assert about["B4"].value == 4 and about["B5"].value == "=me" and about["B5"].data_type == "s"
    assert about.freeze_panes is None and about.column_dimensions["B"].width == 60


def test_package_parts_are_well_formed() -> None:
    with zipfile.ZipFile(io.BytesIO(_book())) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= names
        assert {"xl/styles.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet3.xml"} <= names
        for name in names:
            ElementTree.fromstring(z.read(name))  # every part parses
        types = z.read("[Content_Types].xml").decode()
        assert all(f"/xl/worksheets/sheet{i}.xml" in types for i in (1, 2, 3))
        book = z.read("xl/workbook.xml").decode()
        assert "_xlnm._FilterDatabase" in book and "'Daily'!$A$1:$F$5" in book
        assert "'Empty one'!$A$1:$B$2" in book
