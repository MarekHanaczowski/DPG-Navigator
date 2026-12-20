"""Tests for SQLite metadata loading used by the preview panel."""

from __future__ import annotations

import os
import sqlite3
import tracemalloc
from contextlib import closing
from pathlib import PurePosixPath, PureWindowsPath
from unittest.mock import patch

import pytest

from dpg_navigator._preview_sqlite import (
    MAX_CELL_CHARS,
    SQLitePreviewError,
    file_uri,
    load_sqlite_table,
    sqlite_uri,
)


class TestLoadSQLiteTable:
    def test_loads_selected_table_with_bounds(self, tmp_path):
        database_path = tmp_path / "sample.sqlite"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "data" ("a", "b", "c")')
            connection.executemany(
                'INSERT INTO "data" VALUES (?, ?, ?)',
                [(1, 2, 3), (4, 5, 6), (7, 8, 9)],
            )

        table = load_sqlite_table(
            str(database_path),
            table_name="data",
            max_rows=2,
            max_cols=2,
        )

        assert table.headers == ["a", "b"]
        assert table.rows == [["1", "2"], ["4", "5"]]
        assert table.status == "Table: data | 3 total rows (showing first 2 rows, first 2 cols)"
        assert table.tables == ["data"]
        assert table.table_name == "data"

    def test_row_count_is_bounded(self, tmp_path):
        """A table larger than the scan cap reports its total as ``N+``."""
        database_path = tmp_path / "big.sqlite"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "t" ("v")')
            connection.executemany(
                'INSERT INTO "t" VALUES (?)',
                [(i,) for i in range(5)],
            )

        with patch("dpg_navigator._preview_sqlite.MAX_COUNT_SCAN", 3):
            table = load_sqlite_table(
                str(database_path),
                table_name="t",
                max_rows=2,
                max_cols=5,
            )

        assert "3+ total rows" in table.status

    def test_quoted_table_name_is_escaped(self, tmp_path):
        database_path = tmp_path / "quoted.sqlite"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "odd""name" ("value")')
            connection.execute('INSERT INTO "odd""name" VALUES ("safe")')

        table = load_sqlite_table(
            str(database_path),
            table_name='odd"name',
            max_rows=10,
            max_cols=10,
        )

        assert table.headers == ["value"]
        assert table.rows == [["safe"]]
        assert table.table_name == 'odd"name'

    def test_empty_database_returns_empty_status(self, tmp_path):
        database_path = tmp_path / "empty.sqlite"
        with closing(sqlite3.connect(database_path)):
            pass

        table = load_sqlite_table(
            str(database_path),
            table_name=None,
            max_rows=10,
            max_cols=10,
        )

        assert table.headers == []
        assert table.rows == []
        assert table.status == "No tables found"

    def test_missing_database_raises_preview_error(self, tmp_path):
        with pytest.raises(SQLitePreviewError):
            load_sqlite_table(
                str(tmp_path / "missing.sqlite"),
                table_name=None,
                max_rows=10,
                max_cols=10,
            )


def _single_value_db(tmp_path, value) -> str:
    database_path = tmp_path / "cells.sqlite"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute('CREATE TABLE "t" ("v")')
        connection.execute('INSERT INTO "t" VALUES (?)', (value,))
    return str(database_path)


class TestSQLiteCellFormatting:
    def test_long_text_is_truncated_with_ellipsis(self, tmp_path):
        path = _single_value_db(tmp_path, "x" * (MAX_CELL_CHARS + 250))

        table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        cell = table.rows[0][0]
        assert cell == "x" * MAX_CELL_CHARS + "..."

    def test_text_at_limit_is_kept(self, tmp_path):
        path = _single_value_db(tmp_path, "y" * MAX_CELL_CHARS)

        table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        assert table.rows[0][0] == "y" * MAX_CELL_CHARS

    def test_blob_is_summarized_by_length(self, tmp_path):
        path = _single_value_db(tmp_path, sqlite3.Binary(b"\x00\x01" * 2048))

        table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        assert table.rows[0][0] == "<BLOB 4096 bytes>"

    def test_null_and_numbers_still_render(self, tmp_path):
        database_path = tmp_path / "mixed.sqlite"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "t" ("a", "b", "c")')
            connection.execute('INSERT INTO "t" VALUES (NULL, 3, 1.5)')

        table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=5)

        assert table.rows == [["None", "3", "1.5"]]


class _RecordingConnection(sqlite3.Connection):
    executed: list[str] = []
    fail_pragma = False

    def execute(self, sql, *args):  # type: ignore[override]
        type(self).executed.append(sql)
        if self.fail_pragma and sql.upper().startswith("PRAGMA TRUSTED_SCHEMA"):
            raise sqlite3.OperationalError("unknown pragma")
        return super().execute(sql, *args)


class TestSQLiteTrustedSchema:
    def _load_with_recording(self, tmp_path, *, fail_pragma: bool):
        path = _single_value_db(tmp_path, "v")
        real_connect = sqlite3.connect
        _RecordingConnection.executed = []
        _RecordingConnection.fail_pragma = fail_pragma

        def connect(*args, **kwargs):
            return real_connect(*args, factory=_RecordingConnection, **kwargs)

        with patch("dpg_navigator._preview_sqlite.sqlite3.connect", side_effect=connect):
            return load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

    def test_trusted_schema_is_disabled_after_connect(self, tmp_path):
        table = self._load_with_recording(tmp_path, fail_pragma=False)

        assert table.rows == [["v"]]
        normalized = [sql.replace(" ", "").rstrip(";").upper() for sql in _RecordingConnection.executed]
        assert normalized[0] == "PRAGMATRUSTED_SCHEMA=OFF"

    def test_pragma_failure_is_ignored(self, tmp_path):
        table = self._load_with_recording(tmp_path, fail_pragma=True)

        assert table.rows == [["v"]]


def _side_files(path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir() if p.name != path.name and p.name.startswith(path.name))


class TestSQLiteLeavesNoSideFiles:
    """A preview must not write next to the user's database (B-4)."""

    def test_wal_database_without_wal_file_leaves_nothing_behind(self, tmp_path):
        database_path = tmp_path / "wal.db"
        with closing(sqlite3.connect(database_path)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute('CREATE TABLE "t" ("a")')
            connection.execute('INSERT INTO "t" VALUES (1)')
            connection.commit()
        assert _side_files(database_path) == []  # the writer cleaned up on close

        table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=5)

        assert table.rows == [["1"]]
        assert _side_files(database_path) == []  # mode=ro alone left -wal and -shm

    def test_immutable_only_without_a_wal_file(self, tmp_path):
        database_path = tmp_path / "db.sqlite"
        database_path.write_bytes(b"")

        assert sqlite_uri(str(database_path)).endswith("?mode=ro&immutable=1")
        (tmp_path / "db.sqlite-wal").write_bytes(b"")
        assert sqlite_uri(str(database_path)).endswith("?mode=ro")

    def test_live_wal_pages_are_read(self, tmp_path):
        """With a writer still open, committed rows sit in the -wal file only."""
        database_path = tmp_path / "live.db"
        writer = sqlite3.connect(database_path)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute('CREATE TABLE "t" ("a")')
            writer.executemany('INSERT INTO "t" VALUES (?)', [(i,) for i in range(3)])
            writer.commit()
            assert (tmp_path / "live.db-wal").exists()

            table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=5)
        finally:
            writer.close()

        assert table.rows == [["0"], ["1"], ["2"]]


class TestSQLiteGeneratedColumns:
    def test_headers_match_select_star_order(self, tmp_path):
        """``PRAGMA table_info`` omits generated columns; values used to shift."""
        database_path = tmp_path / "orders.db"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "orders" (qty, total AS (qty * price) VIRTUAL, price, note)')
            connection.execute("INSERT INTO \"orders\" (qty, price, note) VALUES (3, 10, 'hello')")

        table = load_sqlite_table(str(database_path), table_name="orders", max_rows=5, max_cols=10)

        assert table.headers == ["qty", "total", "price", "note"]
        assert table.rows == [["3", "30", "10", "hello"]]

    def test_column_cap_counts_generated_columns(self, tmp_path):
        database_path = tmp_path / "gen.db"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "t" (a, b AS (a + 1) STORED, c)')
            connection.execute('INSERT INTO "t" (a, c) VALUES (1, 9)')

        table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=2)

        assert table.headers == ["a", "b"]
        assert table.rows == [["1", "2"]]
        assert table.status.endswith("(showing first 2 cols)")

    def test_odd_column_names_are_quoted(self, tmp_path):
        database_path = tmp_path / "odd.db"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "t" ("we""ird", "a b", "select")')
            connection.execute("INSERT INTO \"t\" VALUES ('q', 2.5, NULL)")

        table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=5)

        assert table.headers == ['we"ird', "a b", "select"]
        assert table.rows == [["q", "2.5", "None"]]


class _StatementLog(sqlite3.Connection):
    statements: list[str] = []

    def cursor(self, *args, **kwargs):  # type: ignore[override]
        cursor = super().cursor(*args, **kwargs)
        log = type(self).statements

        class _Cursor:
            def __getattr__(self, name):
                return getattr(cursor, name)

            def execute(self, sql, *params):
                log.append(sql)
                return cursor.execute(sql, *params)

        return _Cursor()  # type: ignore[return-value]


class TestSQLiteCellsAreCutInSQL:
    """Long values are cut by SQLite, so Python never fetches them whole (B-4)."""

    def _generated_db(self, tmp_path, size: int) -> str:
        database_path = tmp_path / "amplify.db"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute(
                "CREATE TABLE \"t\" (n, b AS (zeroblob(n)) VIRTUAL, s AS (printf('%.*c', n, 'x')) VIRTUAL)"
            )
            connection.execute('INSERT INTO "t" (n) VALUES (?)', (size,))
        return str(database_path)

    def test_big_generated_blob_and_text_are_not_fetched(self, tmp_path):
        size = 8 * 1024 * 1024
        path = self._generated_db(tmp_path, size)

        tracemalloc.start()
        try:
            table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert table.rows == [[str(size), f"<BLOB {size} bytes>", "x" * MAX_CELL_CHARS + "..."]]
        # Fetching the 8 MiB text and blob would allocate well over 16 MB in Python.
        assert peak < 2 * 1024 * 1024

    def test_select_cuts_every_column(self, tmp_path):
        path = _single_value_db(tmp_path, "v")
        real_connect = sqlite3.connect
        _StatementLog.statements = []

        def connect(*args, **kwargs):
            return real_connect(*args, factory=_StatementLog, **kwargs)

        with patch("dpg_navigator._preview_sqlite.sqlite3.connect", side_effect=connect):
            load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        data_select = next(sql for sql in _StatementLog.statements if "typeof" in sql)
        assert "CASE typeof(\"v\") WHEN 'blob' THEN '<BLOB ' || length(\"v\") || ' bytes>'" in data_select
        assert f"WHEN 'text' THEN substr(\"v\", 1, {MAX_CELL_CHARS + 1})" in data_select
        assert 'ELSE "v" END AS "v"' in data_select
        # No statement reads raw rows: ``SELECT *`` only runs with LIMIT 0.
        assert all("LIMIT 0" in sql for sql in _StatementLog.statements if sql.startswith("SELECT *"))

    def test_text_value_that_looks_like_a_blob_label_is_kept(self, tmp_path):
        path = _single_value_db(tmp_path, "<BLOB 3 bytes>")

        table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        assert table.rows == [["<BLOB 3 bytes>"]]

    @pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="Connection.setlimit is Python 3.11+")
    def test_value_length_is_limited(self, tmp_path):
        path = self._generated_db(tmp_path, 4096)

        with (
            patch("dpg_navigator._preview_sqlite.MAX_VALUE_BYTES", 1024),
            pytest.raises(SQLitePreviewError, match="too big"),
        ):
            load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

    @pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="Connection.setlimit is Python 3.11+")
    def test_stored_blob_over_the_length_limit_is_only_measured(self, tmp_path):
        path = _single_value_db(tmp_path, sqlite3.Binary(b"\x01" * 4096))

        with patch("dpg_navigator._preview_sqlite.MAX_VALUE_BYTES", 1024):
            table = load_sqlite_table(path, table_name="t", max_rows=5, max_cols=5)

        assert table.rows == [["<BLOB 4096 bytes>"]]


class TestSQLiteUri:
    def test_windows_drive_path(self):
        assert file_uri(PureWindowsPath(r"C:\data\my db.sqlite")) == "file:///C:/data/my%20db.sqlite"

    def test_unc_path_goes_in_the_path_part(self):
        """SQLite rejects ``file://server/...`` ("invalid uri authority")."""
        assert file_uri(PureWindowsPath(r"\\server\share\dir\x.db")) == "file:////server/share/dir/x.db"

    def test_unc_admin_share_is_percent_encoded(self):
        assert file_uri(PureWindowsPath(r"\\localhost\C$\a#b\x.db")) == "file:////localhost/C%24/a%23b/x.db"

    def test_posix_path(self):
        assert file_uri(PurePosixPath("/srv/a b/x%1.db")) == "file:///srv/a%20b/x%251.db"

    def test_uri_special_characters_still_open(self, tmp_path):
        for name in ("a#b.db", "c%20d.db", "e f.db", "q?x.db" if os.name != "nt" else "r&s.db"):
            database_path = tmp_path / name
            with closing(sqlite3.connect(database_path)) as connection, connection:
                connection.execute('CREATE TABLE "t" ("a")')
                connection.execute('INSERT INTO "t" VALUES (1)')

            table = load_sqlite_table(str(database_path), table_name="t", max_rows=5, max_cols=5)

            assert table.rows == [["1"]], name

    @pytest.mark.skipif(os.name != "nt", reason="UNC paths are Windows-only")
    def test_real_unc_path_opens(self, tmp_path):
        database_path = tmp_path / "unc test.db"
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute('CREATE TABLE "t" ("a")')
            connection.execute('INSERT INTO "t" VALUES (7)')
        resolved = str(database_path.resolve())
        if resolved[1:2] != ":":
            pytest.skip("temp dir is not on a drive letter")
        unc = rf"\\localhost\{resolved[0]}$" + resolved[2:]
        if not os.path.exists(unc):
            pytest.skip("administrative share \\\\localhost\\X$ not reachable")

        table = load_sqlite_table(unc, table_name="t", max_rows=5, max_cols=5)

        assert table.rows == [["7"]]
