"""Real-DearPyGui checks for the user-facing 1.0.0b7 fixes.

Each test drives a genuine ``FileDialog`` (real widgets, real ``JobManager``,
real frame-callback UI pump) through one flow that the mocked unit tests only
cover piecewise: picking a member out of a 7z archive, rejecting a typed file
name, showing a lower-bound directory size, and replaying a subfolder search
typed while the index was still building.

Opt-in (``DPG_INTEGRATION=1``); see ``conftest.py``.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

import dearpygui.dearpygui as dpg
import pytest

from dpg_navigator import _frame_callback
from dpg_navigator._filesystem import MAX_SCAN_DEPTH, DirectoryIndex, DirectoryLister
from dpg_navigator._types import DialogMode, FileEntry

from .dpg_harness import entry_named, make_dialog, pump, wait_until

pytestmark = pytest.mark.integration

_SELECTABLE = "mvAppItemType::mvSelectable"


def _row_selectable(dialog, entry: FileEntry) -> int:
    """Return a clickable cell of *entry*'s row (the one users click)."""
    for row_id, row_entry in dialog.state.row_entries.items():
        if row_entry is entry:
            for child in dpg.get_item_children(row_id, 1) or []:
                if dpg.get_item_type(child) == _SELECTABLE:
                    return child
    raise AssertionError(f"no selectable cell for {entry.name!r}")


def _run_as_dpg_callback(fn: Callable[[], None], timeout: float = 15.0) -> None:
    """Run *fn* off the render thread while frames keep rendering.

    DearPyGui dispatches item callbacks on its own callback thread, so code
    such as ``dpg.split_frame()`` inside a callback relies on the render loop
    advancing in parallel. This mirrors that instead of calling the handler
    on the thread that pumps frames (which would wait forever).
    """
    errors: list[BaseException] = []

    def target() -> None:
        try:
            fn()
        except BaseException as exc:  # re-raised on the test thread below
            errors.append(exc)

    worker = threading.Thread(target=target, name="dpg_test_callback", daemon=True)
    worker.start()
    assert wait_until(lambda: not worker.is_alive(), timeout=timeout), "callback did not finish"
    if errors:
        raise errors[0]


def _windows_labelled(label: str) -> list[int]:
    return [window for window in dpg.get_windows() if dpg.get_item_label(window) == label]


class TestSevenZipMemberSelection:
    """K1: a 7z member chosen in the dialog is extracted and returned."""

    def test_double_click_on_7z_member_returns_extracted_file(self, dpg_viewport, tmp_path):
        py7zr = pytest.importorskip("py7zr")
        payload = b"seven zip payload\n" * 64
        archive = tmp_path / "bundle.7z"
        with py7zr.SevenZipFile(archive, "w") as seven:
            seven.writestr(payload, "docs/readme.txt")
            seven.writestr(b"other", "docs/other.txt")

        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, callback=lambda paths: chosen.append(list(paths)))
        try:
            dialog.show()
            pump()
            dialog.logic.navigate_to(f"{archive}|/docs")
            assert wait_until(lambda: any(e.name == "readme.txt" for e in dialog.state.row_entries.values()))

            entry = entry_named(dialog, "readme.txt")
            cell = _row_selectable(dialog, entry)
            # Two quick clicks on the same row = double click = "open".
            dialog._on_entry_click(cell, None, entry)
            dialog._on_entry_click(cell, None, entry)
            pump()

            assert len(chosen) == 1, f"callback calls: {chosen}"
            assert len(chosen[0]) == 1
            extracted = chosen[0][0]
            assert os.path.isfile(extracted)
            assert "|" not in extracted
            with open(extracted, "rb") as handle:
                assert handle.read() == payload
            assert not dpg.is_item_shown(dialog.tag)
        finally:
            dialog.destroy()
            pump()
            DirectoryLister.cleanup_temp_files()


class TestTypedFileName:
    """W1/D2: a rejected typed name explains why and keeps the dialog open."""

    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param(f"sub{os.sep}escape.txt", id="separator"),
            pytest.param(
                "CON",
                id="windows-reserved",
                marks=pytest.mark.skipif(os.name != "nt", reason="Windows-only name rule"),
            ),
            pytest.param(
                "a?b.txt",
                id="windows-invalid-char",
                marks=pytest.mark.skipif(os.name != "nt", reason="Windows-only name rule"),
            ),
        ],
    )
    def test_modal_dialog_shows_reason_in_status_line(self, dpg_viewport, tmp_path, typed):
        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, modal=True, callback=lambda paths: chosen.append(list(paths)))
        try:
            dialog.show()
            pump()
            dpg.set_value(dialog._filename_input, typed)
            dialog._on_ok(None, None, None)
            pump()

            assert chosen == []
            assert dpg.is_item_shown(dialog.tag)
            assert dpg.is_item_shown(dialog._status_label)
            status = dpg.get_value(dialog._status_label)
            assert status.startswith("Invalid file name: ")
            assert typed in status
        finally:
            dialog.destroy()
            pump()

    def test_non_modal_dialog_opens_message_window(self, dpg_viewport, tmp_path):
        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, modal=False, callback=lambda paths: chosen.append(list(paths)))
        title = "Invalid file name"
        before = set(_windows_labelled(title))
        try:
            dialog.show()
            pump()
            dpg.set_value(dialog._filename_input, f"sub{os.sep}escape.txt")
            _run_as_dpg_callback(lambda: dialog._on_ok(None, None, None))
            pump()

            assert chosen == []
            assert dpg.is_item_shown(dialog.tag)
            opened = [window for window in _windows_labelled(title) if window not in before]
            assert len(opened) == 1, "expected one message window"
        finally:
            for window in _windows_labelled(title):
                if window not in before:
                    dpg.delete_item(window)
            dialog.destroy()
            pump()

    def test_valid_typed_name_is_returned(self, dpg_viewport, tmp_path):
        (tmp_path / "report v1..2.txt").write_text("x")
        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, callback=lambda paths: chosen.append(list(paths)))
        try:
            dialog.show()
            pump()
            dpg.set_value(dialog._filename_input, "report v1..2.txt")
            dialog._on_ok(None, None, None)
            pump()

            assert chosen == [[os.path.join(dialog.state.current_dir, "report v1..2.txt")]]
            assert not dpg.is_item_shown(dialog.tag)
            assert dpg.get_value(dialog._filename_input) == ""
        finally:
            dialog.destroy()
            pump()


class TestCallbackContract:
    """A-5: the callback only gets existing paths that fit the mode."""

    def test_name_clicked_before_entering_a_folder_is_not_returned(self, dpg_viewport, tmp_path):
        (tmp_path / "a.txt").write_text("a")
        sub = tmp_path / "sub"
        sub.mkdir()
        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, callback=lambda paths: chosen.append(list(paths)))
        try:
            dialog.show()

            def listed_root() -> bool:
                return {"a.txt", "sub"} <= {e.name for e in dialog.state.row_entries.values()}

            def listed_sub() -> bool:
                return dialog.state.current_dir == str(sub) and not dialog.state.row_entries

            def click_a_txt() -> None:
                assert wait_until(listed_root)
                file_entry = entry_named(dialog, "a.txt")
                dialog._on_entry_click(_row_selectable(dialog, file_entry), None, file_entry)
                assert dpg.get_value(dialog._filename_input) == "a.txt"

            # Navigation of any kind (here the path box) empties the field.
            click_a_txt()
            dpg.set_value(dialog._path_input, str(sub))
            dialog._on_path_enter(dialog._path_input, None, None)
            assert wait_until(listed_sub)
            assert dpg.get_value(dialog._filename_input) == ""

            # The audit's sequence: click a.txt, double-click sub, press Open.
            dialog.logic.go_up()
            click_a_txt()
            folder = entry_named(dialog, "sub")
            cell = _row_selectable(dialog, folder)
            dialog._on_entry_click(cell, None, folder)
            dialog._on_entry_click(cell, None, folder)
            assert wait_until(listed_sub)
            assert dpg.get_value(dialog._filename_input) == ""

            # Nothing selected or typed in OPEN_FILES: Open does nothing.
            dialog._on_ok(None, None, None)
            pump()
            assert chosen == []
            assert dpg.is_item_shown(dialog.tag)

            # Reopening starts with an empty name too.
            dpg.set_value(dialog._filename_input, "a.txt")
            dialog.hide()
            dialog.show()
            pump()
            assert dpg.get_value(dialog._filename_input) == ""
        finally:
            dialog.destroy()
            pump()

    def test_typed_folder_name_opens_the_folder(self, dpg_viewport, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        chosen: list[list[str]] = []
        dialog = make_dialog(tmp_path, callback=lambda paths: chosen.append(list(paths)))
        try:
            dialog.show()
            pump()
            dpg.set_value(dialog._filename_input, "sub")
            dialog._on_ok(None, None, None)
            pump()

            assert chosen == []
            assert dialog.state.current_dir == str(sub)
            assert dpg.is_item_shown(dialog.tag)
            assert dpg.get_value(dialog._filename_input) == ""
        finally:
            dialog.destroy()
            pump()

    def test_open_dirs_with_nothing_selected_returns_current_folder(self, dpg_viewport, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "inner").mkdir()
        chosen: list[list[str]] = []
        dialog = make_dialog(
            tmp_path,
            mode=DialogMode.OPEN_DIRS,
            callback=lambda paths: chosen.append(list(paths)),
        )
        try:
            dialog.show()
            pump()
            dialog.logic.navigate_to(str(sub))
            assert wait_until(lambda: {e.name for e in dialog.state.row_entries.values()} == {"inner"})

            dialog._on_ok(None, None, None)
            pump()

            assert chosen == [[str(sub)]]
            assert not dpg.is_item_shown(dialog.tag)
        finally:
            dialog.destroy()
            pump()


class TestDirectorySizeColumn:
    """W3: a size cut off at the scan depth is labelled as a lower bound."""

    def test_size_cells_show_exact_and_lower_bound_values(self, dpg_viewport, tmp_path):
        deep = tmp_path / "deep"
        level = deep
        for depth in range(MAX_SCAN_DEPTH + 1):
            level = level / f"l{depth}"
            level.mkdir(parents=True)
            (level / "f.bin").write_bytes(b"x" * 1024)
        small = tmp_path / "small"
        small.mkdir()
        (small / "f.bin").write_bytes(b"x" * 1024)

        dialog = make_dialog(tmp_path, show_dir_size=True)
        try:
            dialog.show()
            pump()
            deep_path = entry_named(dialog, "deep").full_path
            small_path = entry_named(dialog, "small").full_path

            def labels() -> tuple[str, str]:
                cells = dialog.state.pending_size_cells
                if deep_path not in cells or small_path not in cells:
                    return ("", "")
                return (dpg.get_item_label(cells[deep_path]), dpg.get_item_label(cells[small_path]))

            assert wait_until(lambda: "..." not in labels() and "" not in labels()), f"labels: {labels()}"
            deep_label, small_label = labels()
            # Files at depth 1 and 2 count (2 KB); depth >= MAX_SCAN_DEPTH is skipped.
            assert deep_label == ">= 2 KB"
            assert small_label == "1 KB"
            assert deep_label.isascii()
        finally:
            dialog.destroy()
            pump()


class TestSubfolderSearchReplay:
    """W2: a query typed while the index builds still gets subfolder results."""

    def test_query_typed_during_index_build_shows_subfolder_hits(self, dpg_viewport, tmp_path, monkeypatch):
        (tmp_path / "top.txt").write_text("top")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "needle.txt").write_text("found me")

        real_build = DirectoryIndex.build
        build_started = threading.Event()

        def slow_build(self, *args, **kwargs):
            # Longer than the 0.3 s search debounce, so the debounced deep
            # search runs while the index is not ready yet.
            build_started.set()
            time.sleep(1.0)
            return real_build(self, *args, **kwargs)

        monkeypatch.setattr(DirectoryIndex, "build", slow_build)

        dialog = make_dialog(tmp_path, search_subfolders=True)
        try:
            dialog.show()
            pump()
            assert build_started.wait(5.0), "index build was not started"
            dpg.set_value(dialog._search_input, "needle")
            dialog._on_search(dialog._search_input, "needle", None)

            def deep_hit() -> bool:
                names = [entry.full_path for entry in dialog.state.row_entries.values()]
                return dialog.state.deep_separator_row is not None and str(sub / "needle.txt") in names

            assert wait_until(deep_hit, timeout=15.0), (
                f"subfolder hit never appeared; rows: {sorted(e.name for e in dialog.state.row_entries.values())}"
            )
        finally:
            dialog.destroy()
            pump()


_DRAG_PAYLOAD = "mvAppItemType::mvDragPayload"


def _drag_payloads(item: int) -> list[int]:
    """Every drag payload under *item*, in any child slot."""
    found: list[int] = []
    slots = dpg.get_item_children(item) or {}
    for children in slots.values():
        for child in children:
            if dpg.get_item_type(child) == _DRAG_PAYLOAD:
                found.append(child)
            else:
                found.extend(_drag_payloads(child))
    return found


class TestDragPayload:
    """Dragging a row hands the drop target the row's real path."""

    def test_row_payload_carries_path_and_public_type(self, dpg_viewport, tmp_path):
        (tmp_path / "report.txt").write_text("x")
        (tmp_path / "sub").mkdir()
        dialog = make_dialog(tmp_path)
        try:
            dialog.show()
            assert wait_until(lambda: {"report.txt", "sub"} <= {e.name for e in dialog.state.row_entries.values()})

            for name in ("report.txt", "sub"):
                entry = entry_named(dialog, name)
                row = next(row for row, row_entry in dialog.state.row_entries.items() if row_entry is entry)
                payloads = _drag_payloads(row)
                assert len(payloads) == 1, name
                config = dpg.get_item_configuration(payloads[0])
                assert config["payload_type"] == dialog.drag_payload_type
                assert config["drag_data"] == [entry.full_path]
        finally:
            dialog.destroy()


def _settled_pump_target() -> int:
    """The frame the shared pump is armed for, once the callback thread is idle.

    Frame callbacks run on DearPyGui's callback thread, which re-arms the pump
    after the test thread has rendered a frame; wait until that settles.
    """
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        time.sleep(0.1)
        target = _frame_callback._target
        if target is not None and target > dpg.get_frame_count():
            time.sleep(0.1)
            if _frame_callback._target == target:
                return target
    raise AssertionError("the UI pump was never armed for an upcoming frame")


class TestHostFrameCallback:
    """A-2: DearPyGui keeps one callback per frame, so the host application's
    own ``set_frame_callback`` for the frame the dialog's pump armed replaces
    it. The pump must recover, or the table never updates again."""

    @pytest.mark.parametrize("modal", [False, True], ids=["non-modal", "modal"])
    def test_navigation_updates_table_after_host_takes_the_armed_frame(self, dpg_viewport, tmp_path, modal):
        sub = tmp_path / "sub"
        sub.mkdir()
        for index in range(3):
            (sub / f"f{index}.txt").write_text("x")
        dialog = make_dialog(tmp_path, modal=modal, show_preview=False)
        host_calls: list[int] = []
        try:
            dialog.show()
            assert wait_until(lambda: {e.name for e in dialog.state.row_entries.values()} == {"sub"})

            armed = _settled_pump_target()
            dpg.set_frame_callback(armed, lambda: host_calls.append(armed))
            assert wait_until(lambda: host_calls == [armed]), "the host callback did not take the frame"

            dialog.logic.navigate_to(str(sub))

            def listed() -> set[str]:
                return {e.name for e in dialog.state.row_entries.values()}

            assert wait_until(lambda: listed() == {"f0.txt", "f1.txt", "f2.txt"}, timeout=10.0), (
                f"table not updated: {sorted(listed())}, pending listing: {dialog._pending_listing is not None}"
            )
        finally:
            dialog.destroy()
            pump()


class TestUseAfterDestroy:
    """B-2: a destroyed dialog no longer reaches DearPyGui with a dead tag."""

    def test_show_raises_and_hide_is_a_no_op(self, dpg_viewport, tmp_path):
        dialog = make_dialog(tmp_path)
        dialog.show()
        pump()
        dialog.destroy()
        pump()

        with pytest.raises(RuntimeError, match="destroyed"):
            dialog.show()
        dialog.hide()
        dialog.destroy()
        assert not dpg.does_item_exist(dialog.tag)
