"""SQLite metadata loading for the preview panel.

Reads databases in read-only mode and returns table-ready rows without
depending on DearPyGui.
"""

from __future__ import annotations

import os

# MIT licensed
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePath
from urllib.parse import quote_from_bytes

MAX_COUNT_SCAN = 100_000
"""Row-count scan cap.

An exact ``COUNT(*)`` scans the whole table, which is slow for huge tables the
preview only shows a slice of. The count is bounded to this many rows; past it
the total is reported as ``N+``."""


class SQLitePreviewError(Exception):
    """SQLite database data could not be loaded."""


@dataclass(frozen=True)
class SQLiteTable:
    """Table-ready SQLite data."""

    headers: list[str]
    rows: list[list[str]]
    status: str
    tables: list[str]
    table_name: str


MAX_CELL_CHARS = 500
"""Longest cell text shown in the preview; longer values end with ``...``."""

MAX_VALUE_BYTES = 64 * 1024 * 1024
"""Largest string or BLOB SQLite may build while the preview reads (Python 3.11+).

The preview cuts every cell in SQL, so Python never holds a long value, but
SQLite still reads a long text value, or builds a computed one (a generated
column such as ``printf('%.*c', 1e9, 'x')``), in full before cutting it. Past
this size the table fails with "string or blob too big" instead of
allocating up to SQLite's default of 1 GB per cell. Stored BLOBs are only
measured, never read, so the limit does not apply to them. Python 3.10 has
no ``Connection.setlimit`` and keeps SQLite's default.
"""


def _format_cell(value: object) -> str:
    """Render one SQLite value as bounded preview text.

    BLOBs are summarized by length instead of dumping ``bytes`` reprs, and
    long text is cut to :data:`MAX_CELL_CHARS` so one huge value cannot
    bloat the table widget. :func:`load_sqlite_table` already does both in
    SQL (see :func:`_cell_expression`), so a long value never reaches Python.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<BLOB {len(value)} bytes>"
    text = str(value)
    if len(text) > MAX_CELL_CHARS:
        return text[:MAX_CELL_CHARS] + "..."
    return text


def _quote_identifier(identifier: str) -> str:
    """Escape an SQLite identifier for use between double quotes."""
    return identifier.replace('"', '""')


def _cell_expression(column: str) -> str:
    """SQL that reads *column* the way :func:`_format_cell` shows it.

    A BLOB becomes its ``<BLOB n bytes>`` label: ``length()`` and
    ``typeof()`` of a stored BLOB read only its header, not its content.
    Text is cut to one character past :data:`MAX_CELL_CHARS`, so
    ``_format_cell`` still sees that it was longer and adds ``...``. Other
    values pass through. The result is named after the column.
    """
    quoted = f'"{_quote_identifier(column)}"'
    return (
        f"CASE typeof({quoted}) "
        f"WHEN 'blob' THEN '<BLOB ' || length({quoted}) || ' bytes>' "
        f"WHEN 'text' THEN substr({quoted}, 1, {int(MAX_CELL_CHARS) + 1}) "
        f"ELSE {quoted} END AS {quoted}"
    )


def file_uri(path: PurePath) -> str:
    """``file:`` URI of an absolute *path* in the form SQLite accepts.

    Like ``Path.as_uri()``, except for a UNC path: SQLite allows no URI
    authority other than ``localhost``, so ``\\\\server\\share\\x.db`` becomes
    ``file:////server/share/x.db`` (empty authority, the UNC path as the path)
    instead of ``file://server/share/x.db``.
    """
    drive = path.drive
    posix = path.as_posix()
    if len(drive) == 2 and drive[1] == ":":
        # Windows drive path: file:///C:/dir/x.db
        prefix, rest = "file:///" + drive, posix[2:]
    else:
        # UNC (posix starts with "//server/share") or POSIX (starts with "/").
        prefix, rest = "file://", posix
    return prefix + quote_from_bytes(os.fsencode(rest))


def sqlite_uri(path: str) -> str:
    """Read-only URI for the database at *path*.

    ``mode=ro`` on a database in WAL mode still creates ``-wal`` and ``-shm``
    files next to it, and leaves them there. Without a ``-wal`` file no
    writer has uncommitted pages, so the file is opened ``immutable``: no
    locks and no side files. A ``-wal`` file means a writer may be active;
    its pages must be read, so that database is opened ``mode=ro``.
    """
    resolved = Path(path).resolve()
    query = "mode=ro" if os.path.exists(f"{resolved}-wal") else "mode=ro&immutable=1"
    return f"{file_uri(resolved)}?{query}"


def load_sqlite_table(
    path: str,
    *,
    table_name: str | None,
    max_rows: int,
    max_cols: int,
) -> SQLiteTable:
    """Load one SQLite table into bounded table-ready data."""
    try:
        connection = sqlite3.connect(sqlite_uri(path), uri=True, timeout=5)
    except sqlite3.Error as exc:
        raise SQLitePreviewError(str(exc)) from exc

    try:
        # Untrusted database: do not let schema objects (views, triggers,
        # defaults) call application-defined or side-effecting SQL functions.
        # Older SQLite builds (< 3.31) do not know the pragma; ignore that.
        connection.execute("PRAGMA trusted_schema=OFF;")
    except sqlite3.Error:
        pass

    try:
        setlimit = getattr(connection, "setlimit", None)  # Python 3.11+
        length_limit = getattr(sqlite3, "SQLITE_LIMIT_LENGTH", None)
        if setlimit is not None and length_limit is not None:
            setlimit(length_limit, MAX_VALUE_BYTES)

        cursor = connection.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = [row[0] for row in cursor.fetchall()]
        if not tables:
            return SQLiteTable([], [], "No tables found", [], "")

        selected_table = tables[0]
        if table_name is not None and table_name in tables:
            selected_table = table_name
        safe_table_name = _quote_identifier(selected_table)

        # Column names in ``SELECT *`` order. ``PRAGMA table_info`` leaves out
        # generated columns, which ``SELECT *`` returns, and would shift values
        # under the wrong headers. ``LIMIT 0`` reads no row.
        # Table name originates from sqlite_master and is quoted above; it cannot
        # be a parameter in SQLite, so B608 is a false positive here.
        cursor.execute(f'SELECT * FROM "{safe_table_name}" LIMIT 0;')  # nosec B608
        all_columns = [str(column[0]) for column in cursor.description or ()]
        columns = all_columns[:max_cols]

        headers: list[str] = []
        rows: list[list[str]] = []
        if columns:
            # Each cell is cut in SQL (_cell_expression), so a huge value is
            # never fetched; the headers come from this SELECT itself.
            select_list = ", ".join(_cell_expression(column) for column in columns)
            cursor.execute(
                f'SELECT {select_list} FROM "{safe_table_name}" LIMIT ?;',  # nosec B608
                (max_rows,),
            )
            headers = [str(column[0]) for column in cursor.description]
            rows = [[_format_cell(cell) for cell in row] for row in cursor.fetchall()]

        # Bounded count: scan at most MAX_COUNT_SCAN+1 rows instead of the whole
        # table, so a huge table cannot stall the preview on COUNT(*).
        cursor.execute(
            f'SELECT COUNT(*) FROM (SELECT 1 FROM "{safe_table_name}" LIMIT ?);',  # nosec B608
            (MAX_COUNT_SCAN + 1,),
        )
        counted = cursor.fetchone()[0]
        count_capped = counted > MAX_COUNT_SCAN
        total_rows = MAX_COUNT_SCAN if count_capped else counted
    except sqlite3.Error as exc:
        raise SQLitePreviewError(str(exc)) from exc
    finally:
        connection.close()

    total_label = f"{total_rows}+" if count_capped else str(total_rows)
    status = f"Table: {selected_table} | {total_label} total rows"
    truncated = []
    if total_rows > max_rows:
        truncated.append(f"first {max_rows} rows")
    if len(all_columns) > max_cols:
        truncated.append(f"first {max_cols} cols")
    if truncated:
        status += f" (showing {', '.join(truncated)})"

    return SQLiteTable(headers, rows, status, tables, selected_table)
