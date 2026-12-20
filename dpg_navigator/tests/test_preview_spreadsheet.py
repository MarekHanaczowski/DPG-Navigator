"""Tests for Excel metadata loading used by the preview panel."""

from __future__ import annotations

import gc
import os
import zipfile
from unittest.mock import patch

import pytest

from dpg_navigator._preview_spreadsheet import (
    ExcelPreviewError,
    load_excel_table,
)


class _Sheet:
    def __init__(self, title, rows):
        self.title = title
        self._rows = rows

    def iter_rows(self, *, values_only, max_row=None):
        assert values_only is True
        rows = self._rows if max_row is None else self._rows[:max_row]
        self.yielded = 0
        for row in rows:
            self.yielded += 1
            yield row


class _Workbook:
    def __init__(self, sheets, active=None):
        self._sheets = {sheet.title: sheet for sheet in sheets}
        self.sheetnames = list(self._sheets)
        self.active = active
        self.closed = False

    def __getitem__(self, sheet_name):
        return self._sheets[sheet_name]

    def close(self):
        self.closed = True


@pytest.fixture
def book(tmp_path):
    """A file for the loader to open; the fake workbook loaders ignore its bytes."""
    path = tmp_path / "book.xlsx"
    path.write_bytes(b"PK")
    return str(path)


class TestLoadExcelTable:
    def test_loads_selected_sheet_with_bounds(self, book):
        summary = _Sheet("Summary", [("unused",)])
        data = _Sheet(
            "Data",
            [
                ("a", "b", "c"),
                (1, 2, 3),
                (4, 5, 6),
                (7, 8, 9),
            ],
        )
        workbook = _Workbook([summary, data], active=summary)

        table = load_excel_table(
            book,
            sheet_name="Data",
            max_rows=2,
            max_cols=2,
            workbook_loader=lambda *args, **kwargs: workbook,
        )

        assert table.headers == ["a", "b"]
        assert table.rows == [["1", "2"], ["4", "5"]]
        assert table.status == "Sheet: Data | 2+ rows \u00d7 3 cols | (showing first 2 rows, first 2 cols)"
        assert table.sheetnames == ["Summary", "Data"]
        assert table.sheet_name == "Data"
        assert workbook.closed is True
        assert data.yielded == 4

    def test_does_not_scan_past_row_bound(self, book):
        many = [("h1", "h2")] + [(i, i) for i in range(1000)]
        data = _Sheet("Data", many)
        workbook = _Workbook([data], active=data)

        table = load_excel_table(
            book,
            sheet_name="Data",
            max_rows=5,
            max_cols=2,
            workbook_loader=lambda *args, **kwargs: workbook,
        )

        assert data.yielded == 7
        assert table.rows == [["0", "0"], ["1", "1"], ["2", "2"], ["3", "3"], ["4", "4"]]
        assert table.status == "Sheet: Data | 5+ rows \u00d7 2 cols | (showing first 5 rows)"
        assert workbook.closed is True

    def test_exact_count_when_sheet_fits_bound(self, book):
        data = _Sheet(
            "Data",
            [
                ("a", "b"),
                (1, 2),
                (3, 4),
            ],
        )
        workbook = _Workbook([data], active=data)

        table = load_excel_table(
            book,
            sheet_name="Data",
            max_rows=10,
            max_cols=10,
            workbook_loader=lambda *args, **kwargs: workbook,
        )

        assert data.yielded == 3
        assert table.rows == [["1", "2"], ["3", "4"]]
        assert table.status == "Sheet: Data | 2 rows \u00d7 2 cols"
        assert workbook.closed is True

    def test_empty_workbook_returns_empty_status(self, book):
        workbook = _Workbook([])

        table = load_excel_table(
            book,
            sheet_name=None,
            max_rows=10,
            max_cols=10,
            workbook_loader=lambda *args, **kwargs: workbook,
        )

        assert table.headers == []
        assert table.rows == []
        assert table.status == "No sheets found"
        assert workbook.closed is True

    def test_missing_backend_raises_preview_error(self):
        with pytest.raises(ExcelPreviewError):
            load_excel_table(
                "book.xlsx",
                sheet_name=None,
                max_rows=10,
                max_cols=10,
                workbook_loader=None,
            )

    def test_rejects_oversized_file(self):
        with (
            patch("dpg_navigator._preview_spreadsheet.ooxml_exceeds_preview_limit", return_value=True),
            pytest.raises(ExcelPreviewError, match="too large"),
        ):
            load_excel_table(
                "huge.xlsx",
                sheet_name=None,
                max_rows=10,
                max_cols=10,
                workbook_loader=lambda *args, **kwargs: None,
            )

    def test_missing_file_raises_preview_error(self, tmp_path):
        with pytest.raises(ExcelPreviewError):
            load_excel_table(
                str(tmp_path / "missing.xlsx"),
                sheet_name=None,
                max_rows=10,
                max_cols=10,
                workbook_loader=lambda *args, **kwargs: _Workbook([]),
            )


def _corrupt_workbook(tmp_path):
    """A valid zip with a broken worksheet part.

    openpyxl fails while loading it and leaves its ZipFile open; before the
    fix the file stayed locked (WinError 32) until a full garbage collection.
    """
    openpyxl = pytest.importorskip("openpyxl")
    good = tmp_path / "good.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "x"
    workbook.save(good)
    corrupt = tmp_path / "corrupt.xlsx"
    with zipfile.ZipFile(good) as source, zipfile.ZipFile(corrupt, "w") as target:
        for info in source.infolist():
            data = b"<broken" if info.filename == "xl/worksheets/sheet1.xml" else source.read(info.filename)
            target.writestr(info, data)
    return corrupt


class TestFailedLoadReleasesTheFile:
    """openpyxl leaves its ZipFile open when loading fails; the loader's own
    handle must close anyway, or the file stays locked on Windows (B-6)."""

    def test_handle_closed_after_a_failed_load(self, tmp_path):
        handles = []

        def failing_loader(handle, **kwargs):
            handles.append(handle)
            # Keep the handle reachable the way openpyxl's traceback cycle does.
            failing_loader.leaked = handle  # type: ignore[attr-defined]
            raise ValueError("broken workbook")

        path = tmp_path / "book.xlsx"
        path.write_bytes(b"PK\x03\x04")
        with pytest.raises(ExcelPreviewError, match="broken workbook"):
            load_excel_table(str(path), sheet_name=None, max_rows=10, max_cols=10, workbook_loader=failing_loader)

        assert len(handles) == 1
        assert handles[0].closed

    def test_handle_closed_when_reading_the_sheet_fails(self, book):
        handles = []

        class _BrokenSheet(_Sheet):
            def iter_rows(self, *, values_only, max_row=None):
                raise ValueError("bad sheet xml")

        def loader(handle, **kwargs):
            handles.append(handle)
            sheet = _BrokenSheet("Data", [])
            return _Workbook([sheet], active=sheet)

        with pytest.raises(ExcelPreviewError, match="bad sheet xml"):
            load_excel_table(book, sheet_name=None, max_rows=10, max_cols=10, workbook_loader=loader)

        assert handles[0].closed

    def test_corrupt_workbook_can_be_renamed_right_after_the_error(self, tmp_path):
        corrupt = _corrupt_workbook(tmp_path)

        gc.disable()  # the lock used to last until a full garbage collection
        try:
            with pytest.raises(ExcelPreviewError):
                load_excel_table(str(corrupt), sheet_name=None, max_rows=200, max_cols=50)
            moved = tmp_path / "moved.xlsx"
            os.rename(corrupt, moved)  # WinError 32 while a handle is open
        finally:
            gc.enable()
        assert moved.exists()

    def test_real_workbook_still_loads_from_the_handle(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "ok.xlsx"
        workbook = openpyxl.Workbook()
        workbook.active.append(["name", "qty"])
        workbook.active.append(["apple", 3])
        workbook.save(path)

        table = load_excel_table(str(path), sheet_name=None, max_rows=10, max_cols=10)

        assert table.headers == ["name", "qty"]
        assert table.rows == [["apple", "3"]]
        os.rename(path, tmp_path / "renamed.xlsx")
