"""Tests for FileDialog glue: selection, archives, sidebar drives, adapters.

DearPyGui is mocked. Path validation and listing helpers are imported from
``dpg_navigator._filesystem`` rather than reimplemented here.
"""

from __future__ import annotations

import os
import time
import zipfile
from contextlib import contextmanager
from unittest.mock import MagicMock, call, patch

import pytest

from dpg_navigator._dialog import FileDialog
from dpg_navigator._filesystem import (
    DirectoryIndex,
    DirectoryLister,
    build_selection_list,
    validate_folder_name,
)
from dpg_navigator._types import DialogConfig, DialogMode, FileEntry
from dpg_navigator.dialog._state import DialogState
from dpg_navigator.dialog._ui import DialogUIBuilder


class TestSidebarDriveLoading:
    def test_sidebar_build_defers_drive_enumeration(self):
        builder = DialogUIBuilder.__new__(DialogUIBuilder)
        builder.dialog = MagicMock()
        builder.dialog._sidebar.get_width.return_value = 200
        builder.dialog._destroyed = False
        builder.logic = MagicMock()
        builder.config = MagicMock(
            show_shortcuts=True,
            custom_dirs=[],
        )

        with (
            patch("dpg_navigator.dialog._ui.dpg") as mock_dpg,
            patch("dpg_navigator.dialog._ui.get_special_dirs", return_value={}),
            patch("dpg_navigator.dialog._ui.get_drives") as get_drives,
            patch("dpg_navigator.dialog._ui.JobManager.submit") as submit,
        ):
            mock_dpg.child_window.return_value = MagicMock()
            builder._build_sidebar("dialog", 56)

        get_drives.assert_not_called()
        submit.assert_called_once_with(
            builder._load_sidebar_drives,
            "dialog_shortcut_menu",
        )
        builder.dialog._arm_sidebar_drive_poll.assert_called_once()
        builder.dialog._sidebar.render.assert_called_once()
        assert builder.dialog._sidebar.render.call_args.kwargs["drives"] == []

    def test_delayed_drive_result_is_stored_not_applied(self):
        builder = DialogUIBuilder.__new__(DialogUIBuilder)
        builder.dialog = MagicMock()
        builder.dialog._destroyed = False
        builder.dialog._sidebar = MagicMock()

        def delayed_drives():
            time.sleep(0.01)
            return ["/slow-network-mount"]

        with (
            patch(
                "dpg_navigator.dialog._ui.get_drives",
                side_effect=delayed_drives,
            ),
            patch("dpg_navigator.dialog._ui.dpg") as mock_dpg,
        ):
            builder._load_sidebar_drives("dialog_shortcut_menu")

        mock_dpg.mutex.assert_not_called()
        builder.dialog._sidebar.update_drives.assert_not_called()
        assert builder.dialog._pending_sidebar_drives == (
            "dialog_shortcut_menu",
            ["/slow-network-mount"],
        )


class TestTagProperty:
    def test_tag_returns_tag_in_use(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._config = DialogConfig(tag="picker_1a2b3c4d")
        assert dialog.tag == "picker_1a2b3c4d"

    def test_drag_payload_type_is_the_rows_payload_type(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._payload_type = "ws_picker"
        assert dialog.drag_payload_type == "ws_picker"

    def test_tag_is_read_only(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._config = DialogConfig(tag="picker")
        with pytest.raises(AttributeError):
            dialog.tag = "other"  # type: ignore[misc]


class TestSidebarDrivePoll:
    def teardown_method(self):
        FileDialog._sidebar_poll_targets = []
        FileDialog._sidebar_poll_armed = False

    def test_apply_updates_sidebar_on_main_thread(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._destroyed = False
        dialog._pending_sidebar_drives = ("tag", ["/mnt"])
        dialog._awaiting_sidebar_drives = True
        dialog._sidebar = MagicMock()
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.does_item_exist.return_value = True
            dialog._apply_pending_sidebar_drives()
        dialog._sidebar.update_drives.assert_called_once_with(["/mnt"])
        assert dialog._awaiting_sidebar_drives is False
        assert dialog._pending_sidebar_drives is None

    def test_poll_reschedules_while_waiting(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._destroyed = False
        dialog._pending_sidebar_drives = None
        dialog._awaiting_sidebar_drives = True
        FileDialog._sidebar_poll_targets = [dialog]
        FileDialog._sidebar_poll_armed = True
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_frame_count.return_value = 4
            FileDialog._poll_sidebar_drives()
        mock_dpg.set_frame_callback.assert_called_once()
        assert FileDialog._sidebar_poll_targets == [dialog]
        assert FileDialog._sidebar_poll_armed is True

    def test_arm_registers_nothing_new_while_a_frame_is_ahead(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._destroyed = False
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_frame_count.return_value = 4
            dialog._arm_sidebar_drive_poll()
            dialog._arm_sidebar_drive_poll()
        mock_dpg.set_frame_callback.assert_called_once()
        assert dialog in FileDialog._sidebar_poll_targets

    def test_arm_does_not_trust_the_armed_flag(self):
        """The flag can claim a poll is coming when the host application's
        own ``set_frame_callback`` replaced it; the helper decides."""
        dialog = FileDialog.__new__(FileDialog)
        dialog._destroyed = False
        FileDialog._sidebar_poll_armed = True
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_frame_count.return_value = 4
            dialog._arm_sidebar_drive_poll()
        mock_dpg.set_frame_callback.assert_called_once()
        assert dialog in FileDialog._sidebar_poll_targets


# ── Path traversal validation ───────────────────────────────────


class TestPathTraversalValidation:
    """Test validate_folder_name() imported from dpg_navigator._filesystem."""

    def test_simple_name_valid(self, tmp_path):
        assert validate_folder_name("MyFolder", str(tmp_path)) is None

    def test_name_with_spaces_valid(self, tmp_path):
        assert validate_folder_name("My Folder", str(tmp_path)) is None

    def test_name_with_dash_valid(self, tmp_path):
        assert validate_folder_name("my-folder", str(tmp_path)) is None

    def test_name_with_underscore_valid(self, tmp_path):
        assert validate_folder_name("my_folder_2024", str(tmp_path)) is None

    def test_unicode_name_valid(self, tmp_path):
        assert validate_folder_name("Dokumenty", str(tmp_path)) is None

    def test_dot_dot_rejected(self, tmp_path):
        assert validate_folder_name("..", str(tmp_path)) is not None

    def test_parent_traversal_rejected(self, tmp_path):
        assert validate_folder_name("../../etc", str(tmp_path)) is not None

    def test_path_separator_rejected(self, tmp_path):
        name = f"folder{os.sep}subfolder"
        assert validate_folder_name(name, str(tmp_path)) is not None

    @pytest.mark.skipif(os.altsep is None, reason="No alt separator on this OS")
    def test_alt_separator_rejected(self, tmp_path):
        name = f"folder{os.altsep}subfolder"
        assert validate_folder_name(name, str(tmp_path)) is not None

    def test_hidden_folder_name_valid(self, tmp_path):
        """Dot-prefix folders (like .git) should be allowed."""
        assert validate_folder_name(".git", str(tmp_path)) is None

    def test_double_dot_in_middle_rejected(self, tmp_path):
        assert validate_folder_name("folder/../escape", str(tmp_path)) is not None

    def test_backslash_on_windows(self, tmp_path):
        """On Windows, backslash is os.sep so it should be rejected."""
        if os.sep == "\\":
            assert validate_folder_name("folder\\sub", str(tmp_path)) is not None

    def test_forward_slash_on_windows(self, tmp_path):
        """On Windows, / is os.altsep so it should be rejected."""
        if os.altsep == "/":
            assert validate_folder_name("folder/sub", str(tmp_path)) is not None

    def test_empty_name(self, tmp_path):
        """Empty name is rejected."""
        assert validate_folder_name("", str(tmp_path)) is not None

    def test_whitespace_name(self, tmp_path):
        assert validate_folder_name("   ", str(tmp_path)) is not None

    def test_single_dot_rejected(self, tmp_path):
        """Bare '.' is not a valid new folder name."""
        assert validate_folder_name(".", str(tmp_path)) is not None

    def test_error_message_contains_name(self, tmp_path):
        """Error messages from validate_folder_name include the offending name."""
        result = validate_folder_name("..", str(tmp_path))
        assert ".." in result


# ── Selection return logic ──────────────────────────────────────


class TestReturnSelectionLogic:
    """Test build_selection_list() imported from dpg_navigator._filesystem."""

    def test_selected_files_returned_as_is(self):
        result = build_selection_list(["/tmp/a.txt"], "", "/tmp")
        assert result == ["/tmp/a.txt"]

    def test_multiple_selected_files(self):
        files = ["/tmp/a.txt", "/tmp/b.txt"]
        result = build_selection_list(files, "", "/tmp")
        assert result == files

    def test_typed_name_when_no_selection(self):
        result = build_selection_list([], "myfile.txt", "/home/user")
        assert result == [os.path.join("/home/user", "myfile.txt")]

    def test_typed_name_stripped(self):
        result = build_selection_list([], "  myfile.txt  ", "/home/user")
        assert result == [os.path.join("/home/user", "myfile.txt")]

    def test_empty_typed_name_returns_empty(self):
        result = build_selection_list([], "", "/home/user")
        assert result == []

    def test_whitespace_typed_name_returns_empty(self):
        result = build_selection_list([], "   ", "/home/user")
        assert result == []

    def test_selected_files_take_priority_over_typed(self):
        """When files are selected, typed name is ignored."""
        result = build_selection_list(["/tmp/selected.txt"], "typed.txt", "/tmp")
        assert result == ["/tmp/selected.txt"]

    def test_typed_name_builds_full_path(self, tmp_path):
        result = build_selection_list([], "test.py", str(tmp_path))
        expected = os.path.join(str(tmp_path), "test.py")
        assert result == [expected]

    def test_does_not_mutate_input(self):
        """build_selection_list must return a NEW list, not modify the input."""
        original = ["/tmp/a.txt"]
        result = build_selection_list(original, "", "/tmp")
        assert result == original
        assert result is not original

    def test_typed_name_rejects_parent_traversal(self, tmp_path):
        result = build_selection_list([], "..", str(tmp_path))
        assert result == []

    def test_typed_name_rejects_path_separators(self, tmp_path):
        result = build_selection_list([], f"sub{os.sep}file.txt", str(tmp_path))
        assert result == []

    def test_typed_name_rejects_dotdot_segment(self, tmp_path):
        result = build_selection_list([], f"..{os.sep}escape.txt", str(tmp_path))
        assert result == []


class TestFileDialogArchiveSelection:
    """FileDialog._return_selection extracts archive members and surfaces failures."""

    def _dialog(self, tmp_path, selected):
        dialog = FileDialog.__new__(FileDialog)
        dialog.state = DialogState()
        dialog.state.selected_files = selected
        dialog.state.current_dir = str(tmp_path)
        dialog._callback = MagicMock()
        dialog._filename_input = 1
        dialog._status_label = 2
        dialog._config = DialogConfig(modal=True, tag="sel_archive_test")
        dialog.hide = MagicMock()
        return dialog

    def test_oversized_member_shows_error_and_keeps_dialog_open(self, tmp_path):
        archive_path = tmp_path / "large.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/large.txt", "x" * 32)
        dialog = self._dialog(tmp_path, [f"{archive_path}|/docs/large.txt"])
        dialog._MAX_ARCHIVE_EXTRACT_SIZE = 8
        try:
            with patch("dpg_navigator._dialog.dpg") as mock_dpg:
                mock_dpg.get_value.return_value = ""
                mock_dpg.does_item_exist.return_value = True
                mock_dpg.get_item_label.return_value = "File Dialog"
                dialog._return_selection()
                status = mock_dpg.set_value.call_args[0][1]
            dialog._callback.assert_not_called()
            dialog.hide.assert_not_called()
            assert "Extraction Error" in status
            assert "large.txt" in status
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_rejected_typed_name_shows_message_and_keeps_dialog_open(self, tmp_path):
        dialog = self._dialog(tmp_path, [])
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_value.return_value = f"sub{os.sep}escape.txt"
            mock_dpg.does_item_exist.return_value = True
            dialog._return_selection()
            status = mock_dpg.set_value.call_args[0][1]
        dialog.hide.assert_not_called()
        dialog._callback.assert_not_called()
        assert status.startswith("Invalid file name:")
        assert "path separator" in status

    def test_valid_typed_name_returns_path(self, tmp_path):
        (tmp_path / "report.txt").write_text("x")
        dialog = self._dialog(tmp_path, [])
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_value.return_value = "report.txt"
            mock_dpg.does_item_exist.return_value = True
            dialog._return_selection()
        dialog.hide.assert_called_once()
        dialog._callback.assert_called_once_with([os.path.join(str(tmp_path), "report.txt")])

    def test_typed_name_of_a_missing_file_keeps_dialog_open(self, tmp_path):
        dialog = self._dialog(tmp_path, [])
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_value.return_value = "new_report.txt"
            mock_dpg.does_item_exist.return_value = True
            dialog._return_selection()
            status = mock_dpg.set_value.call_args[0][1]
        dialog.hide.assert_not_called()
        dialog._callback.assert_not_called()
        assert status.startswith("File not found: ")
        assert os.path.join(str(tmp_path), "new_report.txt") in status

    def test_nothing_selected_or_typed_does_nothing(self, tmp_path):
        dialog = self._dialog(tmp_path, [])
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_value.return_value = ""
            mock_dpg.does_item_exist.return_value = True
            dialog._return_selection()
        dialog.hide.assert_not_called()
        dialog._callback.assert_not_called()
        mock_dpg.set_value.assert_not_called()

    def test_member_within_limit_invokes_callback(self, tmp_path):
        archive_path = tmp_path / "ok.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/readme.txt", "hello")
        dialog = self._dialog(tmp_path, [f"{archive_path}|/docs/readme.txt"])
        dialog._MAX_ARCHIVE_EXTRACT_SIZE = 1024
        try:
            with patch("dpg_navigator._dialog.dpg") as mock_dpg:
                mock_dpg.get_value.return_value = ""
                mock_dpg.does_item_exist.return_value = True
                mock_dpg.get_item_label.return_value = "File Dialog"
                dialog._return_selection()
            dialog.hide.assert_called_once()
            dialog._callback.assert_called_once()
            resolved = dialog._callback.call_args[0][0]
            assert len(resolved) == 1
            assert os.path.isfile(resolved[0])
        finally:
            DirectoryLister.cleanup_temp_files()


# ── Double-click detection logic ────────────────────────────────


class TestDoubleClickLogic:
    """Exercise the real ``FileDialog._is_double_click`` with a patched clock."""

    @staticmethod
    def _dialog(last_time: float, last_sender: int | None) -> FileDialog:
        dialog = FileDialog.__new__(FileDialog)
        dialog.state = DialogState()
        dialog.state.last_click_time = last_time
        dialog.state.last_clicked_element = last_sender
        return dialog

    @staticmethod
    def _click(dialog: FileDialog, sender: int, now: float) -> bool:
        with patch("dpg_navigator._dialog.time.monotonic", return_value=now):
            return dialog._is_double_click(sender)

    def test_threshold_constant(self):
        assert FileDialog.DOUBLE_CLICK_THRESHOLD == 0.5

    def test_fast_same_element_is_double_and_resets(self):
        dialog = self._dialog(1000.0, 42)
        assert self._click(dialog, 42, 1000.2) is True
        assert dialog.state.last_click_time == 0
        assert dialog.state.last_clicked_element is None

    def test_slow_same_element_not_double(self):
        dialog = self._dialog(1000.0, 42)
        assert self._click(dialog, 42, 1001.0) is False
        assert dialog.state.last_click_time == 1001.0
        assert dialog.state.last_clicked_element == 42

    def test_fast_different_element_not_double(self):
        dialog = self._dialog(1000.0, 42)
        assert self._click(dialog, 99, 1000.2) is False
        assert dialog.state.last_clicked_element == 99

    def test_exactly_at_threshold_not_double(self):
        dialog = self._dialog(1000.0, 42)
        assert self._click(dialog, 42, 1000.0 + FileDialog.DOUBLE_CLICK_THRESHOLD) is False

    def test_no_previous_click_not_double(self):
        dialog = self._dialog(0.0, None)
        assert self._click(dialog, 42, 1000.0) is False

    def test_third_click_after_double_starts_over(self):
        dialog = self._dialog(1000.0, 42)
        assert self._click(dialog, 42, 1000.1) is True
        assert self._click(dialog, 42, 1000.2) is False
        assert self._click(dialog, 42, 1000.3) is True


# ── Path traversal with symlinks ───────────────────────────────


class TestPathTraversalSymlinks:
    """Test that symlink-based escapes are blocked by realpath validation.

    Uses the real validate_folder_name from dpg_navigator._filesystem.
    """

    @pytest.mark.skipif(os.name == "nt", reason="Symlinks need privileges on Windows")
    def test_symlink_escape_blocked(self, tmp_path):
        """Symlink pointing outside current_dir should be allowed as a name
        (it's just a folder name, not a symlink creation). The validation
        checks the NAME, not existing filesystem entries."""
        # The name "escape_link" is a valid folder name (no .. or separators)
        assert validate_folder_name("escape_link", str(tmp_path)) is None

    @pytest.mark.skipif(os.name == "nt", reason="Symlinks need privileges on Windows")
    def test_realpath_resolves_through_existing_symlink(self, tmp_path):
        """If a symlink exists at the target path, realpath resolves it.
        The folder won't be created (exist_ok=False), but validation
        should still check the resolved path is under current_dir."""
        outside = tmp_path / "outside"
        outside.mkdir()
        inside = tmp_path / "workdir"
        inside.mkdir()
        # Create a symlink inside workdir pointing to outside
        (inside / "sneaky").symlink_to(outside)
        # Now validate: resolved path of workdir/sneaky = outside, which
        # is NOT under workdir
        result = validate_folder_name("sneaky", str(inside))
        assert result is not None


# ── Folder creation execution tests ────────────────────────────


def _folder_logic(current_dir: str):
    """Real DialogLogic with recording callbacks, for folder-creation tests."""
    from dpg_navigator.dialog._logic import DialogLogic

    state = DialogState()
    state.current_dir = current_dir
    errors: list[tuple[str, str]] = []
    listings: list[list[FileEntry]] = []
    logic = DialogLogic(
        state=state,
        config=DialogConfig(search_subfolders=False, show_dir_size=False),
        refresh_ui_cb=lambda entries, _gen: listings.append(list(entries)),
        show_error_cb=lambda title, msg: errors.append((title, msg)),
        update_path_input_cb=lambda _path: None,
        update_size_cell_cb=lambda *_args: None,
    )
    return logic, errors, listings


class TestCreateNewFolderExecution:
    """Folder creation through the production ``DialogLogic._create_new_folder``."""

    def test_successful_creation_refreshes_listing(self, tmp_path):
        logic, errors, listings = _folder_logic(str(tmp_path))
        logic._create_new_folder("new_folder")
        assert errors == []
        assert (tmp_path / "new_folder").is_dir()
        assert any(entry.name == "new_folder" for entry in listings[-1])

    def test_name_is_stripped(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("  padded  ")
        assert errors == []
        assert (tmp_path / "padded").is_dir()

    def test_already_exists(self, tmp_path):
        (tmp_path / "existing").mkdir()
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("existing")
        assert errors == [("Folder exists", "A folder named 'existing' already exists.")]

    def test_empty_name_rejected(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("   ")
        assert errors == [("Invalid name", "Folder name cannot be empty.")]

    def test_path_traversal_blocked(self, tmp_path):
        before = sorted(os.listdir(tmp_path.parent))
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("..")
        assert errors and errors[0][0] == "Invalid folder name"
        assert sorted(os.listdir(tmp_path.parent)) == before

    def test_separator_in_name_blocked(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder(f"a{os.sep}b")
        assert errors and errors[0][0] == "Invalid folder name"
        assert not (tmp_path / "a").exists()

    def test_nested_path_traversal_blocked(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("../../escape")
        assert errors and errors[0][0] == "Invalid folder name"

    def test_unicode_name_created(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder("Nowy Folder")
        assert errors == []
        assert (tmp_path / "Nowy Folder").is_dir()

    def test_dot_prefix_allowed(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder(".config")
        assert errors == []
        assert (tmp_path / ".config").is_dir()

    def test_refused_inside_archive(self, tmp_path):
        archive_path = tmp_path / "pack.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("a.txt", "x")
        logic, errors, _ = _folder_logic(f"{archive_path}|/")
        logic._create_new_folder("inner")
        assert errors == [("Not supported", "Cannot create folders inside an archive.")]

    def test_os_error_is_reported(self, tmp_path):
        logic, errors, _ = _folder_logic(str(tmp_path))
        with patch("dpg_navigator.dialog._logic.os.makedirs", side_effect=PermissionError("denied")):
            logic._create_new_folder("locked")
        assert len(errors) == 1
        assert errors[0][0] == "Error"
        assert "denied" in errors[0][1]


# ── Async directory size cache logic ──────────────────────────


class TestSizeCacheLogic:
    """Directory-size cache behavior through the production code paths."""

    @staticmethod
    def _logic(root, cells=None):
        from dpg_navigator.dialog._logic import DialogLogic

        state = DialogState()
        state.current_dir = str(root)
        return DialogLogic(
            state=state,
            config=DialogConfig(search_subfolders=False, show_dir_size=True),
            refresh_ui_cb=lambda *_args: None,
            show_error_cb=lambda *_args: None,
            update_path_input_cb=lambda *_args: None,
            update_size_cell_cb=(lambda p, text: cells.append((p, text))) if cells is not None else (lambda *_a: None),
        )

    @staticmethod
    def _run_now(fn, *args, **kwargs):
        fn(*args, **kwargs)

    def test_cache_ttl_constant(self):
        assert FileDialog._SIZE_CACHE_TTL == 60.0

    def test_size_job_fills_cache_and_cell(self, tmp_path):
        sub = tmp_path / "subdir"
        sub.mkdir()
        (sub / "data.txt").write_text("12345678")  # 8 bytes
        cells: list[tuple[str, str]] = []
        logic = self._logic(tmp_path, cells)

        with patch("dpg_navigator.dialog._logic.JobManager.submit", side_effect=self._run_now):
            logic.start_size_computation([str(sub)])

        size, stamp = logic.state.size_cache[str(sub)]
        assert size == 8
        # Stamped on the monotonic clock, the one the listing reads the TTL on.
        assert 0 <= time.monotonic() - stamp < FileDialog._SIZE_CACHE_TTL
        assert cells == [(str(sub), "8 B")]

    def test_empty_dir_caches_zero(self, tmp_path):
        empty = tmp_path / "empty_dir"
        empty.mkdir()
        logic = self._logic(tmp_path)

        with patch("dpg_navigator.dialog._logic.JobManager.submit", side_effect=self._run_now):
            logic.start_size_computation([str(empty)])

        assert logic.state.size_cache[str(empty)][0] == 0

    def test_generation_change_stops_remaining_dirs(self, tmp_path):
        dirs = []
        for i in range(3):
            d = tmp_path / f"dir_{i}"
            d.mkdir()
            (d / "f.txt").write_text("x" * (i + 1))
            dirs.append(str(d))
        logic = self._logic(tmp_path)

        def bump_generation(_path, _text):
            logic.state.bg_generation += 1  # e.g. the user navigated away

        logic.update_size_cell = bump_generation
        with patch("dpg_navigator.dialog._logic.JobManager.submit", side_effect=self._run_now):
            logic.start_size_computation(dirs)

        assert list(logic.state.size_cache) == [dirs[0]]

    def test_size_job_skipped_when_nothing_to_measure(self, tmp_path):
        logic = self._logic(tmp_path)
        with patch("dpg_navigator.dialog._logic.JobManager.submit") as submit:
            logic.start_size_computation([])
        submit.assert_not_called()

    def test_f5_clears_cache_and_refreshes(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog.state = DialogState()
        dialog.logic = MagicMock()
        dialog.state.size_cache.update({"/tmp/a": (100, time.monotonic()), "/tmp/b": (200, time.monotonic())})

        with (
            patch.object(FileDialog, "_is_dialog_active", return_value=True),
            patch.object(FileDialog, "_refresh_listing", create=True) as refresh,
        ):
            dialog._on_key_f5(None, None, None)

        assert dialog.state.size_cache == {}
        dialog.logic._dir_index.invalidate.assert_called_once()
        refresh.assert_called_once()

    def test_sort_by_size_uses_cached_dir_size(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog.state = DialogState()
        big = FileEntry("big", "/tmp/big", True, None, 1.0, False)
        small = FileEntry("small", "/tmp/small", True, None, 1.0, False)
        dialog.state.row_entries = {11: small, 12: big}
        dialog.state.size_cache = {"/tmp/big": (1000, time.monotonic()), "/tmp/small": (10, time.monotonic())}

        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_item_children.side_effect = lambda _item, slot: (
                [100, 101, 102, 103] if slot == 0 else [1, 11, 12]
            )
            dialog._on_sort("table", [(103, -1)], None)  # column 3 = Size, descending

        mock_dpg.reorder_items.assert_called_once_with("table", 1, [1, 12, 11])


# ── Polish characters in validation and selection ─────────────


class TestPolishCharactersValidation:
    """Verify that validate_folder_name and build_selection_list
    handle Polish diacritics correctly."""

    def test_validate_polish_folder_name(self, tmp_path):
        """Polish folder names pass validation."""
        assert validate_folder_name("Zdjęcia", str(tmp_path)) is None

    def test_validate_all_diacritics(self, tmp_path):
        """Folder name with all Polish diacritics passes validation."""
        assert validate_folder_name("ąćęłńóśźż", str(tmp_path)) is None

    def test_validate_polish_with_spaces(self, tmp_path):
        """Polish name with spaces passes validation."""
        assert validate_folder_name("Nowy Katalog Źródeł", str(tmp_path)) is None

    def test_validate_polish_uppercase(self, tmp_path):
        """Polish uppercase characters pass validation."""
        assert validate_folder_name("ĄĆĘŁŃÓŚŹŻ", str(tmp_path)) is None

    def test_validate_polish_traversal_still_blocked(self, tmp_path):
        """Path traversal with Polish characters is still blocked."""
        assert validate_folder_name("../Zdjęcia", str(tmp_path)) is not None

    def test_validate_polish_separator_still_blocked(self, tmp_path):
        """Separator in Polish-named path is still blocked."""
        name = f"Ścieżka{os.sep}podkatalog"
        assert validate_folder_name(name, str(tmp_path)) is not None

    def test_build_selection_polish_typed_name(self):
        """Typed Polish filename is combined with current_dir."""
        result = build_selection_list([], "zdjęcie.png", "/home/user")
        assert result == [os.path.join("/home/user", "zdjęcie.png")]

    def test_build_selection_polish_selected_files(self):
        """Selected files with Polish names returned as-is."""
        files = ["/tmp/łąka.txt", "/tmp/żółć.py"]
        result = build_selection_list(files, "", "/tmp")
        assert result == files

    def test_build_selection_polish_typed_stripped(self):
        """Whitespace around Polish typed name is stripped."""
        result = build_selection_list([], "  książka.txt  ", "/home")
        assert result == [os.path.join("/home", "książka.txt")]

    def test_create_polish_folder(self, tmp_path):
        """Full folder creation flow with Polish name succeeds."""
        name = "Różne dokumenty"
        logic, errors, _ = _folder_logic(str(tmp_path))
        logic._create_new_folder(name)
        assert errors == []
        assert (tmp_path / name).is_dir()


# ── Preview image extension tests ──────────────────────────────


class TestDialogCompatibilityAdapters:
    def test_keyboard_mixin_adapters_share_dialog_state(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog.state = DialogState()
        dialog.logic = MagicMock()

        size_cache: dict[str, tuple[int | None, float]] = {"file.txt": (4, 1.0)}
        directory_index = DirectoryIndex()
        selected_files = ["/tmp/file.txt"]
        selected_elements = [11]
        row_entries = {
            12: FileEntry("file.txt", "/tmp/file.txt", False, 4, 1.0, False),
        }

        dialog._size_cache = size_cache
        dialog._dir_index = directory_index
        dialog._selected_files = selected_files
        dialog._selected_elements = selected_elements
        dialog._row_entries = row_entries
        dialog._current_dir = "/tmp"
        dialog._focused_row_index = 2
        dialog._last_clicked_element = 11

        assert dialog.state.size_cache is size_cache
        assert dialog.logic._dir_index is directory_index
        assert dialog.state.selected_files is selected_files
        assert dialog.state.selected_elements is selected_elements
        assert dialog.state.row_entries is row_entries
        assert dialog.state.current_dir == "/tmp"
        assert dialog.state.focused_row_index == 2
        assert dialog.state.last_clicked_element == 11


# ── Construction contract ───────────────────────────────────────


def _on_select(paths: list[str]) -> None:
    """A host callback."""


_CONFIG = DialogConfig(title="From config", tag="ctor_contract")


@contextmanager
def _headless_construction():
    """Run the real ``FileDialog.__init__`` with every DearPyGui collaborator mocked."""
    count = FileDialog._instance_count
    with (
        patch("dpg_navigator._dialog.dpg") as mock_dpg,
        patch("dpg_navigator._dialog.PreviewPanel"),
        patch("dpg_navigator._dialog.IconRegistry"),
        patch("dpg_navigator._dialog.DialogUIBuilder"),
        patch("dpg_navigator._dialog.JobManager"),
        patch.object(FileDialog, "_ensure_ui_pump"),
    ):
        mock_dpg.does_item_exist.return_value = False
        try:
            yield mock_dpg
        finally:
            FileDialog._instance_count = count


class TestConstructionContract:
    """``FileDialog(...)`` never drops an argument silently."""

    @pytest.mark.parametrize(
        ("build", "title", "callback"),
        [
            pytest.param(lambda: FileDialog(), "File Dialog", None, id="nothing"),
            pytest.param(lambda: FileDialog(_on_select), "File Dialog", _on_select, id="callback"),
            pytest.param(lambda: FileDialog(_CONFIG), "From config", None, id="config"),
            pytest.param(lambda: FileDialog(_CONFIG, _on_select), "From config", _on_select, id="config-callback"),
            pytest.param(
                lambda: FileDialog(config=_CONFIG, callback=_on_select),
                "From config",
                _on_select,
                id="keywords",
            ),
            pytest.param(
                lambda: FileDialog(callback=_on_select, title="Options"),
                "Options",
                _on_select,
                id="callback-keyword-options",
            ),
            pytest.param(
                lambda: FileDialog(_on_select, title="Options"),
                "Options",
                _on_select,
                id="callback-positional-options",
            ),
        ],
    )
    def test_accepted_forms(self, build, title, callback):
        with _headless_construction():
            dialog = build()
        assert dialog._config.title == title
        assert dialog._callback is callback
        # Every navigation reaches the dialog, which empties the file-name field.
        assert dialog.logic.navigated == dialog._on_navigated

    @pytest.mark.parametrize(
        ("build", "message"),
        [
            pytest.param(lambda: FileDialog(config=_CONFIG, modal=False), "not both", id="config-and-options"),
            pytest.param(lambda: FileDialog(_CONFIG, title="x"), "not both", id="positional-config-and-options"),
            pytest.param(lambda: FileDialog(_on_select, _CONFIG), "config first", id="swapped"),
            pytest.param(lambda: FileDialog(_on_select, _on_select), "must be a DialogConfig", id="two-callbacks"),
            pytest.param(lambda: FileDialog("not a function"), "callable", id="string"),
            pytest.param(lambda: FileDialog(callback="x"), "callable", id="string-keyword"),
            pytest.param(lambda: FileDialog(_CONFIG, 42), "callable", id="config-and-number"),
            pytest.param(lambda: FileDialog(modal="no"), "modal must be a bool", id="string-bool-option"),
        ],
    )
    def test_rejected_forms_raise_before_any_dpg_item(self, build, message):
        with _headless_construction() as mock_dpg, pytest.raises(TypeError, match=message):
            build()
        mock_dpg.does_item_exist.assert_not_called()


class TestChangeCallback:
    def test_rejects_non_callable(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._callback = _on_select
        for bad in ("on_select", None, 3):
            with pytest.raises(TypeError, match="callable"):
                dialog.change_callback(bad)  # type: ignore[arg-type]
        assert dialog._callback is _on_select

    def test_replaces_callback(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._callback = None
        dialog.change_callback(_on_select)
        assert dialog._callback is _on_select


# ── Callback contract ───────────────────────────────────────────

_FILENAME = 8
_STATUS = 9


def _contract_dialog(tmp_path, mode=DialogMode.OPEN_FILES, selected=None, current=None) -> FileDialog:
    dialog = FileDialog.__new__(FileDialog)
    dialog.state = DialogState()
    dialog.state.selected_files = list(selected or [])
    dialog.state.selected_elements = [77] if selected else []
    dialog.state.current_dir = str(current or tmp_path)
    dialog._callback = MagicMock()
    dialog._filename_input = _FILENAME
    dialog._status_label = _STATUS
    dialog._config = DialogConfig(modal=True, tag="contract_test", mode=mode)
    dialog.logic = MagicMock()
    dialog.hide = MagicMock()  # type: ignore[method-assign]
    return dialog


class TestReturnSelectionContract:
    """The callback gets a non-empty list of existing paths that fit the mode."""

    def _press_open(self, dialog: FileDialog, typed: str = "") -> MagicMock:
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.get_value.return_value = typed
            mock_dpg.does_item_exist.return_value = True
            mock_dpg.get_item_label.return_value = "File Dialog"
            dialog._return_selection()
        return mock_dpg

    def test_open_dirs_with_nothing_selected_returns_current_folder(self, tmp_path):
        dialog = _contract_dialog(tmp_path, DialogMode.OPEN_DIRS)
        mock_dpg = self._press_open(dialog)
        dialog._callback.assert_called_once_with([str(tmp_path)])
        dialog.hide.assert_called_once()
        mock_dpg.set_value.assert_called_once_with(_FILENAME, "")

    def test_open_dirs_inside_an_archive_explains_instead_of_extracting(self, tmp_path):
        archive_path = tmp_path / "pack.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/a.txt", "a")
        for selected in ([], [f"{archive_path}|/docs"]):
            dialog = _contract_dialog(tmp_path, DialogMode.OPEN_DIRS, selected, current=f"{archive_path}|/")
            mock_dpg = self._press_open(dialog)
            status = mock_dpg.set_value.call_args[0][1]
            assert status == "Not supported: Folders inside an archive cannot be selected."
            dialog._callback.assert_not_called()
            dialog.hide.assert_not_called()

    def test_typed_folder_in_open_files_is_opened(self, tmp_path):
        (tmp_path / "sub").mkdir()
        dialog = _contract_dialog(tmp_path)
        self._press_open(dialog, "sub")
        dialog.logic.navigate_to.assert_called_once_with(os.path.join(str(tmp_path), "sub"))
        dialog._callback.assert_not_called()
        dialog.hide.assert_not_called()

    def test_typed_absolute_folder_in_open_files_is_opened(self, tmp_path):
        (tmp_path / "sub").mkdir()
        dialog = _contract_dialog(tmp_path / "sub")
        self._press_open(dialog, str(tmp_path))
        dialog.logic.navigate_to.assert_called_once_with(str(tmp_path))
        dialog._callback.assert_not_called()

    def test_selected_folder_in_open_files_is_not_returned(self, tmp_path):
        (tmp_path / "sub").mkdir()
        dialog = _contract_dialog(tmp_path, selected=[str(tmp_path / "sub")])
        mock_dpg = self._press_open(dialog)
        assert mock_dpg.set_value.call_args[0][1].startswith("Not a file: ")
        dialog._callback.assert_not_called()

    def test_selection_and_name_are_reset_before_the_callback_runs(self, tmp_path):
        (tmp_path / "a.txt").write_text("a")
        dialog = _contract_dialog(tmp_path, selected=[str(tmp_path / "a.txt")])
        seen: dict[str, object] = {}

        def callback(paths: list[str]) -> None:
            seen["paths"] = paths
            seen["selected"] = list(dialog.state.selected_files)
            seen["elements"] = list(dialog.state.selected_elements)
            seen["hidden"] = dialog.hide.called

        dialog._callback = callback
        mock_dpg = self._press_open(dialog, "a.txt")
        assert seen == {"paths": [str(tmp_path / "a.txt")], "selected": [], "elements": [], "hidden": True}
        mock_dpg.set_value.assert_called_once_with(_FILENAME, "")

    def test_cancel_hides_without_callback(self, tmp_path):
        dialog = _contract_dialog(tmp_path)
        dialog._on_cancel(None, None, None)
        dialog.hide.assert_called_once()
        dialog._callback.assert_not_called()

    def test_escape_hides_without_callback(self, tmp_path):
        dialog = _contract_dialog(tmp_path)
        with patch.object(FileDialog, "_is_dialog_active", return_value=True):
            dialog._on_key_escape(None, None, None)
        dialog.hide.assert_called_once()
        dialog._callback.assert_not_called()


class TestFileNameFieldIsCleared:
    """A name picked in one folder is never returned joined to another."""

    def test_navigation_clears_the_field(self):
        dialog = FileDialog.__new__(FileDialog)
        dialog._filename_input = _FILENAME
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            mock_dpg.does_item_exist.return_value = True
            dialog._on_navigated("/elsewhere")
        mock_dpg.set_value.assert_called_once_with(_FILENAME, "")

    def test_navigation_before_the_ui_exists_is_harmless(self):
        dialog = FileDialog.__new__(FileDialog)
        with patch("dpg_navigator._dialog.dpg") as mock_dpg:
            dialog._on_navigated("/elsewhere")
        mock_dpg.set_value.assert_not_called()

    def test_show_clears_the_field_even_when_navigation_fails(self, tmp_path):
        dialog = _contract_dialog(tmp_path)
        dialog._destroyed = False
        dialog._pending_listing = None
        dialog._pending_listing_gen = None
        dialog._pending_sidebar_drives = None
        dialog._awaiting_sidebar_drives = False
        dialog._pending_size_updates = []
        dialog._pending_path_input = None
        dialog._path_input = 10
        with patch("dpg_navigator._dialog.dpg") as mock_dpg, patch.object(FileDialog, "_ensure_ui_pump"):
            mock_dpg.does_item_exist.return_value = True
            dialog.show()  # logic is a mock: the navigation reports nothing
        mock_dpg.set_value.assert_called_once_with(_FILENAME, "")


# ── Click and keyboard selection by mode ────────────────────────

_DIR = FileEntry("sub", "/root/sub", True, None, 1.0, False)
_FILE = FileEntry("a.txt", "/root/a.txt", False, 1, 1.0, False)
_CELL = 55


def _click_dialog(mode=DialogMode.OPEN_FILES, multi_selection=True) -> FileDialog:
    dialog = FileDialog.__new__(FileDialog)
    dialog._config = DialogConfig(tag="click_test", mode=mode, multi_selection=multi_selection)
    dialog.state = DialogState()
    dialog.logic = MagicMock()
    dialog._preview = MagicMock()
    dialog._explorer_table = 7
    dialog._filename_input = _FILENAME
    return dialog


def _click(dialog: FileDialog, entry: FileEntry, *, ctrl: bool, toggled_on: bool = True) -> MagicMock:
    with (
        patch("dpg_navigator._dialog.dpg") as mock_dpg,
        patch("dpg_navigator._dialog._platform.is_mod_key_down", return_value=ctrl),
    ):
        mock_dpg.get_value.return_value = toggled_on  # DearPyGui toggles before the callback
        mock_dpg.get_item_children.return_value = []
        dialog._on_entry_click(_CELL, None, entry)
    return mock_dpg


class TestEntryClickByMode:
    def test_ctrl_click_on_folder_in_open_files_is_not_selected(self):
        dialog = _click_dialog()
        mock_dpg = _click(dialog, _DIR, ctrl=True)
        assert dialog.state.selected_files == []
        assert dialog.state.selected_elements == []
        mock_dpg.set_value.assert_called_once_with(_CELL, False)  # highlight taken back
        dialog._preview.update.assert_not_called()

    def test_ctrl_click_on_file_in_open_files_is_selected(self):
        dialog = _click_dialog()
        _click(dialog, _FILE, ctrl=True)
        assert dialog.state.selected_files == [_FILE.full_path]
        assert dialog.state.selected_elements == [_CELL]

    def test_ctrl_click_on_folder_in_open_dirs_is_selected(self):
        dialog = _click_dialog(DialogMode.OPEN_DIRS)
        _click(dialog, _DIR, ctrl=True)
        assert dialog.state.selected_files == [_DIR.full_path]

    def test_ctrl_click_without_multi_selection_is_a_plain_click(self):
        dialog = _click_dialog(multi_selection=False)
        dialog.state.selected_files = ["/root/old.txt"]
        mock_dpg = _click(dialog, _FILE, ctrl=True)
        assert dialog.state.selected_files == [_FILE.full_path]
        mock_dpg.set_value.assert_any_call(_FILENAME, "a.txt")

    def test_click_on_folder_in_open_files_clears_the_file_name(self):
        dialog = _click_dialog()
        mock_dpg = _click(dialog, _DIR, ctrl=False)
        mock_dpg.set_value.assert_any_call(_FILENAME, "")
        assert dialog.state.selected_files == []

    def test_click_on_folder_in_open_dirs_selects_it(self):
        dialog = _click_dialog(DialogMode.OPEN_DIRS)
        mock_dpg = _click(dialog, _DIR, ctrl=False)
        assert dialog.state.selected_files == [_DIR.full_path]
        assert call(_FILENAME, "") not in mock_dpg.set_value.call_args_list


def _keyboard_dialog(mode: DialogMode) -> FileDialog:
    dialog = FileDialog.__new__(FileDialog)
    dialog._config = DialogConfig(tag="kb_mode", mode=mode)
    dialog.state = DialogState()
    dialog.logic = MagicMock()
    dialog._preview = MagicMock()
    dialog._explorer_table = 1
    dialog._finish_pending_rows = MagicMock()  # type: ignore[method-assign]
    dialog._filename_input = _FILENAME
    for name in ("_path_input", "_new_folder_input", "_search_input"):
        setattr(dialog, name, None)
    return dialog


# table 1 -> rows 10 (sub/), 20 (a.txt), 30 (b.txt); each row: Name group + a cell
_B_FILE = FileEntry("b.txt", "/root/b.txt", False, 1, 1.0, False)
_CHILDREN = {1: [10, 20, 30], 10: [11, 12], 20: [21, 22], 30: [31, 32], 11: [13]}
_USER_DATA = {12: _DIR, 13: _DIR, 22: _FILE, 32: _B_FILE}


class TestKeyboardSelectionByMode:
    def _select_all(self, dialog: FileDialog) -> MagicMock:
        with patch("dpg_navigator._keyboard.dpg") as mock_dpg, patch("dpg_navigator._keyboard._platform") as plat:
            mock_dpg.does_item_exist.return_value = True
            mock_dpg.is_item_shown.return_value = True
            mock_dpg.get_active_window.return_value = "kb_mode"
            mock_dpg.is_item_active.return_value = False
            mock_dpg.get_item_children.side_effect = lambda item, slot: _CHILDREN.get(item, [])
            mock_dpg.get_item_user_data.side_effect = _USER_DATA.get
            plat.is_mod_key_down.return_value = True
            dialog._on_key_a(None, None, None)
        return mock_dpg

    def test_ctrl_a_in_open_files_selects_files_only(self):
        dialog = _keyboard_dialog(DialogMode.OPEN_FILES)
        dialog.state.last_clicked_element = 13  # the folder row was clicked first
        mock_dpg = self._select_all(dialog)
        assert dialog.state.selected_files == [_FILE.full_path, _B_FILE.full_path]
        assert call(12, True) not in mock_dpg.set_value.call_args_list
        mock_dpg.set_value.assert_any_call(22, True)
        mock_dpg.set_value.assert_any_call(32, True)
        mock_dpg.set_value.assert_any_call(13, False)  # its highlight no longer looks selected

    def test_ctrl_a_in_open_dirs_selects_folders_only(self):
        dialog = _keyboard_dialog(DialogMode.OPEN_DIRS)
        dialog.state.last_clicked_element = 13
        mock_dpg = self._select_all(dialog)
        assert dialog.state.selected_files == [_DIR.full_path]
        mock_dpg.set_value.assert_called_once_with(12, True)

    @pytest.mark.parametrize("mode", [DialogMode.OPEN_FILES, DialogMode.OPEN_DIRS])
    def test_arrow_onto_a_folder(self, mode):
        dialog = _keyboard_dialog(mode)
        dialog.state.row_entries = {10: _DIR}
        with patch("dpg_navigator._keyboard.dpg") as mock_dpg:
            mock_dpg.get_item_children.side_effect = lambda item, slot: {1: [10], 10: [12]}.get(item, [])
            mock_dpg.get_item_user_data.side_effect = _USER_DATA.get
            mock_dpg.does_item_exist.return_value = False
            dialog._select_row_by_index(0)
        if mode is DialogMode.OPEN_FILES:
            assert dialog.state.selected_files == []
            mock_dpg.set_value.assert_any_call(_FILENAME, "")
        else:
            assert dialog.state.selected_files == [_DIR.full_path]
            assert call(_FILENAME, "") not in mock_dpg.set_value.call_args_list
