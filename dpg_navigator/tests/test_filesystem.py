"""Tests for dpg_navigator._filesystem — DirectoryLister (pure logic, no DPG)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import uuid
import zipfile
from unittest.mock import MagicMock, patch

import pytest

from dpg_navigator._filesystem import (
    ARCHIVE_FOLDER_ERROR,
    INDEX_SCAN_DEPTH,
    MAX_SCAN_DEPTH,
    DirectoryIndex,
    DirectoryLister,
    SelectionOutcome,
    _name_error,
    build_selection_list,
    is_archive_virtual_path,
    is_within_directory,
    resolve_archive_selection,
    resolve_selection,
    split_archive_path,
    typed_name_error,
    validate_folder_name,
)
from dpg_navigator._types import DialogMode, FileEntry

# ── format_size ─────────────────────────────────────────────────


class TestFormatSize:
    def test_none_returns_dash(self):
        assert DirectoryLister.format_size(None) == "-"

    def test_zero(self):
        assert DirectoryLister.format_size(0) == "0 B"

    def test_bytes(self):
        assert DirectoryLister.format_size(500) == "500 B"

    def test_one_byte(self):
        assert DirectoryLister.format_size(1) == "1 B"

    def test_exactly_1kb(self):
        assert DirectoryLister.format_size(1024) == "1 KB"

    def test_kilobytes(self):
        assert DirectoryLister.format_size(2048) == "2 KB"

    def test_exactly_1mb(self):
        assert DirectoryLister.format_size(2**20) == "1 MB"

    def test_megabytes(self):
        result = DirectoryLister.format_size(5 * 2**20)
        assert result == "5 MB"

    def test_exactly_1gb(self):
        assert DirectoryLister.format_size(2**30) == "1.0 GB"

    def test_gigabytes(self):
        result = DirectoryLister.format_size(3 * 2**30)
        assert result == "3.0 GB"

    def test_exactly_1tb(self):
        assert DirectoryLister.format_size(2**40) == "1.0 TB"

    def test_terabytes(self):
        result = DirectoryLister.format_size(5 * 2**40)
        assert result == "5.0 TB"

    def test_boundary_just_below_kb(self):
        result = DirectoryLister.format_size(1023)
        assert result == "1023 B"

    def test_boundary_just_below_mb(self):
        result = DirectoryLister.format_size(2**20 - 1)
        assert "KB" in result

    def test_large_tb_value(self):
        result = DirectoryLister.format_size(10 * 2**40)
        assert result == "10.0 TB"


# ── format_time ─────────────────────────────────────────────────


class TestFormatTime:
    def test_returns_string(self):
        result = DirectoryLister.format_time(1700000000.0)
        assert isinstance(result, str)

    def test_non_empty(self):
        result = DirectoryLister.format_time(1700000000.0)
        assert len(result) > 0

    def test_epoch_zero(self):
        result = DirectoryLister.format_time(0.0)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_matches_strftime_format(self):
        ts = 1700000000.0
        expected = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
        assert DirectoryLister.format_time(ts) == expected

    def test_recent_timestamp(self):
        ts = time.time()
        result = DirectoryLister.format_time(ts)
        assert isinstance(result, str)


from dpg_navigator.vfs import VFSRegistry

# ── get_size ───────────────────────────────────────────────────


class TestGetSize:
    def test_file_size(self, tmp_tree):
        path = str(tmp_tree / "file_a.txt")
        result = VFSRegistry.get_provider(path).get_size(path, is_dir=False, show_dir_size=False)
        assert result == 10

    def test_directory_no_show_dir_size(self, tmp_tree):
        path = str(tmp_tree / "dir_alpha")
        result = VFSRegistry.get_provider(path).get_size(path, is_dir=True, show_dir_size=False)
        assert result is None

    def test_directory_with_show_dir_size(self, tmp_tree):
        path = str(tmp_tree / "dir_alpha")
        result = VFSRegistry.get_provider(path).get_size(path, is_dir=True, show_dir_size=True)
        assert isinstance(result, int)
        assert result >= 7  # nested.txt = 7 bytes

    def test_empty_directory_size(self, empty_dir):
        result = VFSRegistry.get_provider(str(empty_dir)).get_size(str(empty_dir), is_dir=True, show_dir_size=True)
        assert result == 0

    def test_nonexistent_file(self, tmp_path):
        path = str(tmp_path / "nonexistent.txt")
        result = VFSRegistry.get_provider(path).get_size(path, is_dir=False, show_dir_size=False)
        assert result is None

    def test_file_size_matches_content(self, tmp_tree):
        path = str(tmp_tree / "file_b.py")
        result = VFSRegistry.get_provider(path).get_size(path, is_dir=False, show_dir_size=False)
        assert result == 20


# ── list_directory ──────────────────────────────────────────────


class TestListDirectory:
    def test_returns_list(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        assert isinstance(result, list)

    def test_all_entries_are_file_entry(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        for entry in result:
            assert isinstance(entry, FileEntry)

    def test_empty_directory(self, empty_dir):
        result = DirectoryLister.list_directory(str(empty_dir))
        assert result == []

    def test_nonexistent_directory(self, tmp_path):
        result = DirectoryLister.list_directory(str(tmp_path / "nonexistent"))
        assert result == []

    def test_contains_files_and_dirs(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        has_file = any(not e.is_dir for e in result)
        has_dir = any(e.is_dir for e in result)
        assert has_file
        assert has_dir

    def test_dirs_sorted_before_files(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        saw_file = False
        for entry in result:
            if not entry.is_dir:
                saw_file = True
            elif saw_file:
                pytest.fail(f"Directory {entry.name!r} appears after a file")

    def test_alphabetical_within_group(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        dirs = [e.name.lower() for e in result if e.is_dir]
        files = [e.name.lower() for e in result if not e.is_dir]
        assert dirs == sorted(dirs)
        assert files == sorted(files)

    def test_hidden_files_excluded_by_default(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=False)
        names = [e.name for e in result]
        assert ".hidden_file" not in names
        assert ".hidden_dir" not in names

    def test_hidden_files_included_when_requested(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        names = [e.name for e in result]
        assert ".hidden_file" in names
        assert ".hidden_dir" in names

    def test_dirs_only(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), dirs_only=True, show_hidden=True)
        for entry in result:
            assert entry.is_dir, f"Non-directory {entry.name!r} in dirs_only listing"

    def test_file_filter_py(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), file_filter=".py", show_hidden=True)
        files = [e for e in result if not e.is_dir]
        for f in files:
            assert f.name.lower().endswith(".py"), f"{f.name} doesn't match .py filter"

    def test_file_filter_txt(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), file_filter=".txt", show_hidden=True)
        files = [e for e in result if not e.is_dir]
        assert any(f.name == "file_a.txt" for f in files)

    def test_file_filter_wildcard_shows_all(self, tmp_tree):
        result_all = DirectoryLister.list_directory(str(tmp_tree), file_filter=".*", show_hidden=True)
        result_wild = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        assert len(result_all) == len(result_wild)

    def test_file_filter_does_not_affect_dirs(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), file_filter=".py", show_hidden=True)
        dirs = [e for e in result if e.is_dir]
        assert len(dirs) > 0, "Dirs should still appear with file filter"

    def test_search_query_filters_by_name(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), search_query="file_a", show_hidden=True)
        assert len(result) == 1
        assert result[0].name == "file_a.txt"

    def test_search_query_case_insensitive(self, tmp_tree):
        result_lower = DirectoryLister.list_directory(str(tmp_tree), search_query="file_a", show_hidden=True)
        result_upper = DirectoryLister.list_directory(str(tmp_tree), search_query="FILE_A", show_hidden=True)
        assert len(result_lower) == len(result_upper)

    def test_search_query_partial_match(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), search_query="alpha", show_hidden=True)
        assert any(e.name == "dir_alpha" for e in result)

    def test_search_query_no_match(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), search_query="zzz_nonexistent", show_hidden=True)
        assert result == []

    def test_entry_has_full_path(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        for entry in result:
            assert os.path.isabs(entry.full_path)
            assert entry.name in entry.full_path

    def test_entry_has_modified_time(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        for entry in result:
            assert isinstance(entry.modified_time, float)
            assert entry.modified_time > 0

    def test_entry_size_for_files(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        for entry in result:
            if not entry.is_dir:
                assert isinstance(entry.size_bytes, int)
                assert entry.size_bytes >= 0

    def test_entry_size_none_for_dirs(self, tmp_tree):
        result = DirectoryLister.list_directory(str(tmp_tree), show_hidden=True)
        for entry in result:
            if entry.is_dir:
                assert entry.size_bytes is None

    def test_permission_error_returns_empty(self, tmp_path):
        """Directory with no read permissions should return empty list."""
        restricted = tmp_path / "restricted"
        restricted.mkdir()
        # On Windows, permission simulation is limited; skip gracefully
        if os.name != "nt":
            restricted.chmod(0o000)
            try:
                result = DirectoryLister.list_directory(str(restricted))
                assert result == []
            finally:
                restricted.chmod(0o755)

    def test_individual_entry_error_skipped_gracefully(self, tmp_path):
        """If one entry raises OSError during stat, it is skipped and the
        rest of the listing proceeds normally."""
        (tmp_path / "good.txt").write_text("ok")
        (tmp_path / "also_good.txt").write_text("ok")

        original_scandir = os.scandir

        class PatchedScanner:
            """Wraps a real scandir iterator to inject a broken entry."""

            def __init__(self, path):
                self._real = original_scandir(path)
                self._path = path
                self._injected = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._real.close()

            def __iter__(self):
                for entry in self._real:
                    if not self._injected and entry.name == "good.txt":
                        self._injected = True
                        broken = MagicMock()
                        broken.name = "broken_entry"
                        broken.path = os.path.join(self._path, "broken_entry")
                        broken.is_dir.side_effect = OSError("simulated stat failure")
                        yield broken
                    yield entry

        with patch("dpg_navigator._filesystem.os.scandir", side_effect=PatchedScanner):
            result = DirectoryLister.list_directory(str(tmp_path))

        names = [e.name for e in result]
        assert "good.txt" in names
        assert "also_good.txt" in names
        assert "broken_entry" not in names

    def test_combined_filters(self, tmp_tree):
        """show_hidden=False + file_filter + search_query together."""
        result = DirectoryLister.list_directory(
            str(tmp_tree),
            show_hidden=False,
            file_filter=".txt",
            search_query="file",
        )
        for entry in result:
            if not entry.is_dir:
                assert entry.name.endswith(".txt")
                assert "file" in entry.name.lower()
            assert not entry.name.startswith(".")

    def test_dir_z_sorted_before_file_a(self, tmp_path):
        """Directory 'zebra' must appear before file 'apple.txt'."""
        (tmp_path / "apple.txt").write_text("a")
        (tmp_path / "zebra").mkdir()
        result = DirectoryLister.list_directory(str(tmp_path))
        assert result[0].name == "zebra"
        assert result[0].is_dir
        assert result[1].name == "apple.txt"
        assert not result[1].is_dir

    def test_case_insensitive_sort(self, tmp_path):
        """Filenames differing only in case should sort case-insensitively."""
        (tmp_path / "Banana.txt").write_text("b")
        (tmp_path / "apple.txt").write_text("a")
        (tmp_path / "Cherry.txt").write_text("c")
        result = DirectoryLister.list_directory(str(tmp_path))
        names = [e.name.lower() for e in result]
        assert names == sorted(names)

    def test_zero_byte_file(self, tmp_path):
        """A 0-byte file should have size_bytes == 0."""
        (tmp_path / "empty.txt").write_text("")
        result = DirectoryLister.list_directory(str(tmp_path))
        assert result[0].size_bytes == 0

    def test_filter_conflict_search_and_extension(self, tmp_path):
        """Search matches name but filter excludes extension -> empty."""
        (tmp_path / "report.txt").write_text("data")
        (tmp_path / "report.py").write_text("code")
        result = DirectoryLister.list_directory(
            str(tmp_path),
            file_filter=".py",
            search_query="report",
        )
        files = [e for e in result if not e.is_dir]
        assert len(files) == 1
        assert files[0].name == "report.py"

    def test_search_hidden_file_excluded(self, tmp_path):
        """Search matches hidden file but show_hidden=False -> excluded."""
        (tmp_path / ".secret.txt").write_text("hidden")
        result = DirectoryLister.list_directory(
            str(tmp_path),
            show_hidden=False,
            search_query="secret",
        )
        assert result == []

    @pytest.mark.skipif(os.name == "nt", reason="Symlinks require elevated privileges on Windows")
    def test_symlink_to_file_followed(self, tmp_path):
        """Symlink to a file should appear as a file entry."""
        target = tmp_path / "real.txt"
        target.write_text("data")
        link = tmp_path / "link.txt"
        link.symlink_to(target)
        result = DirectoryLister.list_directory(str(tmp_path))
        names = {e.name for e in result}
        assert "link.txt" in names
        link_entry = next(e for e in result if e.name == "link.txt")
        assert not link_entry.is_dir

    @pytest.mark.skipif(os.name == "nt", reason="Symlinks require elevated privileges on Windows")
    def test_symlink_to_dir_followed(self, tmp_path):
        """Symlink to a directory should appear as a directory entry."""
        target = tmp_path / "real_dir"
        target.mkdir()
        link = tmp_path / "link_dir"
        link.symlink_to(target)
        result = DirectoryLister.list_directory(str(tmp_path))
        link_entry = next(e for e in result if e.name == "link_dir")
        assert link_entry.is_dir

    @pytest.mark.skipif(os.name == "nt", reason="Symlinks require elevated privileges on Windows")
    def test_broken_symlink_skipped(self, tmp_path):
        """Broken symlink (target deleted) should be silently skipped."""
        target = tmp_path / "gone.txt"
        target.write_text("temp")
        link = tmp_path / "broken_link"
        link.symlink_to(target)
        target.unlink()  # break the symlink
        result = DirectoryLister.list_directory(str(tmp_path))
        names = {e.name for e in result}
        assert "broken_link" not in names

    def test_deeply_nested_dir_size(self, tmp_path):
        """show_dir_size on 3-level deep structure returns correct total."""
        d1 = tmp_path / "level1"
        d2 = d1 / "level2"
        d3 = d2 / "level3"
        d3.mkdir(parents=True)
        (d1 / "a.txt").write_text("12345")  # 5 bytes
        (d2 / "b.txt").write_text("123456789")  # 9 bytes
        (d3 / "c.txt").write_text("12")  # 2 bytes
        size = VFSRegistry.get_provider(str(d1)).get_size(str(d1), is_dir=True, show_dir_size=True)
        assert size == 16

    def test_depth_limited_dir_size(self, tmp_path):
        """The scan stops at MAX_SCAN_DEPTH to prevent runaway scanning."""
        root = tmp_path / "root"
        current = root
        for i in range(MAX_SCAN_DEPTH + 2):
            current = current / f"level{i}"
        current.mkdir(parents=True)
        (current / "deep.txt").write_text("data")  # 4 bytes, beyond limit

        (root / "shallow.txt").write_text("12345")  # 5 bytes, within limit

        size = VFSRegistry.get_provider(str(root)).get_size(str(root), is_dir=True, show_dir_size=True)
        assert size == 5  # only shallow.txt counted

    def test_show_dir_size_integration(self, tmp_path):
        """list_directory with show_dir_size=True should give dirs non-None size."""
        sub = tmp_path / "subdir"
        sub.mkdir()
        (sub / "data.txt").write_text("12345678")  # 8 bytes
        (tmp_path / "root_file.txt").write_text("abc")

        result = DirectoryLister.list_directory(
            str(tmp_path),
            show_dir_size=True,
        )
        dir_entry = next(e for e in result if e.is_dir)
        assert dir_entry.name == "subdir"
        assert dir_entry.size_bytes is not None
        assert dir_entry.size_bytes == 8

        file_entry = next(e for e in result if not e.is_dir)
        assert file_entry.size_bytes == 3


# ── Polish / Unicode characters ────────────────────────────────


class TestExtractFromArchive:
    def test_extract_zip_member(self, tmp_path):
        archive_path = tmp_path / "sample.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/readme.txt", "hello")

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/docs/readme.txt",
            )
            assert extracted is not None
            assert os.path.isfile(extracted)
            with open(extracted, encoding="utf-8") as handle:
                assert handle.read() == "hello"
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_rejects_oversized_member_when_limit_exceeded(self, tmp_path):
        archive_path = tmp_path / "large.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("large.txt", "x" * 32)

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/large.txt",
                max_size=8,
            )
            assert extracted is None
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_allows_oversized_member_for_whitelisted_extension(self, tmp_path):
        archive_path = tmp_path / "report.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("report.pdf", "x" * 32)

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/report.pdf",
                max_size=8,
                allow_large_extensions={".pdf"},
            )
            assert extracted is not None
            assert os.path.isfile(extracted)
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_declared_oversize_rejected_before_write(self, tmp_path):
        archive_path = tmp_path / "stream.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("blob.bin", b"y" * 4096)
        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/blob.bin",
                max_size=64,
            )
            assert extracted is None
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_stream_error_unlinks_partial_write(self, tmp_path):
        """A member whose stream fails mid-write (lying declared size makes
        zipfile raise Bad CRC-32) must not leave a partial file behind."""
        archive_path = tmp_path / "stream.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("blob.bin", b"y" * 4096)

        real_getinfo = zipfile.ZipFile.getinfo

        def lying_getinfo(self, name):
            info = real_getinfo(self, name)
            info.file_size = 1
            return info

        try:
            with patch.object(zipfile.ZipFile, "getinfo", lying_getinfo):
                extracted = DirectoryLister.extract_from_archive(
                    f"{archive_path}|/blob.bin",
                    max_size=64,
                )
            assert extracted is None
            temp_root = DirectoryLister._session_temp_dir
            leftovers = []
            if temp_root and os.path.isdir(temp_root):
                for _root, _dirs, files in os.walk(temp_root):
                    leftovers.extend(files)
            assert leftovers == []
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_streaming_budget_aborts_and_unlinks(self, tmp_path):
        """Direct check of the mid-stream budget abort: the partial write is
        unlinked and OSError propagates."""
        from dpg_navigator.vfs._archive import _extract_zip_member

        class FakeSrc:
            def __init__(self):
                self.reads = 0

            def read(self, _n):
                self.reads += 1
                return b"x" * (64 * 1024) if self.reads <= 4 else b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeZf:
            def open(self, _info, _mode):
                return FakeSrc()

        dest_root = str(tmp_path / "root")
        os.makedirs(dest_root)
        info = zipfile.ZipInfo("big.bin")
        with pytest.raises(OSError, match="budget"):
            _extract_zip_member(FakeZf(), info, dest_root, budget=1024)
        assert not os.path.exists(os.path.join(dest_root, "big.bin"))

    def test_zip_backslash_member_lists_and_extracts(self, tmp_path):
        """Members stored with backslash separators (legacy Windows tools) must
        list as nested paths and remain extractable via the normalized name."""
        archive_path = tmp_path / "legacy.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo("dir\\inner.txt"), b"payload")

        entries = DirectoryLister.list_directory(f"{archive_path}|/", show_hidden=True)
        assert {e.name for e in entries} == {"dir"}

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/dir/inner.txt",
            )
            assert extracted is not None
            with open(extracted, "rb") as fh:
                assert fh.read() == b"payload"
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_archive_listing_hides_dotfiles(self, tmp_path):
        archive_path = tmp_path / "hidden.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("visible.txt", "a")
            zf.writestr(".secret", "b")
        shown = DirectoryLister.list_directory(f"{archive_path}|/", show_hidden=True)
        hidden = DirectoryLister.list_directory(f"{archive_path}|/", show_hidden=False)
        assert {e.name for e in shown} >= {"visible.txt", ".secret"}
        assert {e.name for e in hidden} == {"visible.txt"}


class TestSessionTempDir:
    def test_uses_mkdtemp(self):
        DirectoryLister.cleanup_temp_files()
        DirectoryLister._session_temp_dir = None
        try:
            with patch("dpg_navigator._filesystem.tempfile.mkdtemp", return_value="extracted_tmp") as mkdtemp:
                path = DirectoryLister._get_session_temp_dir()
            mkdtemp.assert_called_once()
            assert mkdtemp.call_args.kwargs["prefix"] == "dpg_navigator_extracted_"
            assert path == "extracted_tmp"
        finally:
            DirectoryLister._session_temp_dir = None


class TestArchiveVirtualPath:
    def test_extension_gate(self):
        assert is_archive_virtual_path("pack.zip|/a")
        assert not is_archive_virtual_path("notes|v1")
        assert not is_archive_virtual_path("plain")

    def test_splits_on_first_pipe_after_archive_name(self):
        """A ``|`` inside a POSIX folder name precedes the real separator."""
        path = "/data/notes|v1/pack.zip|/docs/a.txt"
        assert split_archive_path(path) == ("/data/notes|v1/pack.zip", "/docs/a.txt")
        assert is_archive_virtual_path(path)

    def test_inner_pipe_stays_in_inner_path(self):
        assert split_archive_path("C:\\x\\pack.7z|/a|b.txt") == ("C:\\x\\pack.7z", "/a|b.txt")

    def test_extension_is_case_insensitive(self):
        assert split_archive_path("/d/PACK.ZIP|/") == ("/d/PACK.ZIP", "/")

    def test_no_archive_extension_returns_none(self):
        assert split_archive_path("/data/a|b|c") is None
        assert split_archive_path("/data/plain.zip") is None

    def test_vfs_routing_uses_shared_split(self, tmp_path):
        from dpg_navigator.vfs._archive import ArchiveVFSProvider
        from dpg_navigator.vfs._local import LocalVFSProvider

        path = "/data/notes|v1/pack.zip|/docs"
        assert ArchiveVFSProvider().is_valid_path(path)
        assert not LocalVFSProvider().is_valid_path(path)
        assert LocalVFSProvider().is_valid_path("/data/notes|v1")

    def test_failed_selection_name_uses_inner_path(self, tmp_path):
        missing = f"{tmp_path / 'absent.zip'}|/docs/a|b.txt"
        resolved, failed = resolve_archive_selection([missing])
        assert resolved == []
        assert failed == "a|b.txt"


class TestIsWithinDirectory:
    def test_child_and_self_are_inside(self, tmp_path):
        assert is_within_directory(str(tmp_path / "a" / "b"), str(tmp_path))
        assert is_within_directory(str(tmp_path), str(tmp_path))

    def test_sibling_with_common_prefix_is_outside(self, tmp_path):
        assert not is_within_directory(str(tmp_path) + "-evil", str(tmp_path))

    def test_filesystem_root_contains_children(self):
        root = os.path.abspath(os.sep)
        assert is_within_directory(os.path.join(root, "child"), root)

    def test_value_error_means_outside(self):
        with patch("dpg_navigator.vfs._paths.os.path.commonpath", side_effect=ValueError("different drives")):
            assert not is_within_directory("D:\\x", "C:\\y")

    @pytest.mark.skipif(os.name != "nt", reason="Drive letters are Windows-only")
    def test_different_drives_are_outside(self):
        assert not is_within_directory("D:\\data", "C:\\data")

    def test_validate_folder_name_at_filesystem_root(self):
        """``real_dir + os.sep`` doubled the separator at a root and rejected every name."""
        root = os.path.abspath(os.sep)
        assert validate_folder_name("dpg_navigator_probe_folder", root) is None

    def test_typed_name_at_filesystem_root(self):
        root = os.path.abspath(os.sep)
        assert build_selection_list([], "report.txt", root) == [os.path.join(root, "report.txt")]


class TestNameValidation:
    def test_dotdot_inside_a_name_is_allowed(self, tmp_path):
        assert validate_folder_name("v1..2", str(tmp_path)) is None
        assert validate_folder_name("..hidden", str(tmp_path)) is None
        assert build_selection_list([], "archive..old.txt", str(tmp_path)) == [
            os.path.join(str(tmp_path), "archive..old.txt")
        ]

    def test_exact_dotdot_still_rejected(self, tmp_path):
        assert validate_folder_name("..", str(tmp_path)) is not None
        assert build_selection_list([], "..", str(tmp_path)) == []

    @pytest.mark.parametrize(
        "name", ["CON", "prn", "Aux", "NUL", "COM1", "com9", "LPT1", "lpt9", "CON.txt", "nul .log"]
    )
    def test_windows_reserved_names(self, name):
        error = _name_error(name, "Folder name", windows=True)
        assert error is not None
        assert "reserved" in error or "end with" in error

    @pytest.mark.parametrize("name", ["COM0", "LPT10", "CONSOLE", "con-fig", "nullable"])
    def test_similar_names_are_not_reserved(self, name):
        assert _name_error(name, "Folder name", windows=True) is None

    @pytest.mark.parametrize("char", list('<>:"|?*'))
    def test_windows_invalid_characters(self, char):
        error = _name_error(f"bad{char}name", "File name", windows=True)
        assert error is not None
        assert "not allowed on Windows" in error
        assert char in error

    def test_windows_control_characters(self):
        error = _name_error("bad\x07name", "File name", windows=True)
        assert error is not None and "control characters" in error

    @pytest.mark.parametrize("name", ["trailing.", "trailing "])
    def test_windows_trailing_dot_or_space(self, name):
        error = _name_error(name, "Folder name", windows=True)
        assert error is not None and "dot or a space" in error

    def test_posix_allows_windows_only_restrictions(self):
        assert _name_error("CON", "Folder name", windows=False) is None
        assert _name_error("a:b?", "Folder name", windows=False) is None

    @pytest.mark.skipif(os.name != "nt", reason="Windows rules apply to the host only on nt")
    def test_validate_folder_name_uses_windows_rules_on_nt(self, tmp_path):
        assert "reserved" in validate_folder_name("CON", str(tmp_path))
        assert build_selection_list([], "a?.txt", str(tmp_path)) == []

    def test_typed_name_error_messages(self, tmp_path):
        assert typed_name_error("", str(tmp_path)) is None
        assert typed_name_error(os.path.abspath("x.txt"), str(tmp_path)) is None
        assert typed_name_error("ok.txt", str(tmp_path)) is None
        assert "path separator" in typed_name_error(f"a{os.sep}b.txt", str(tmp_path))


class TestComputeDirSizeInfo:
    def _tree(self, root, depth):
        path = root
        for level in range(depth):
            path = path / f"l{level}"
            path.mkdir()
            (path / "f.bin").write_bytes(b"x" * 1024)
        return root

    def test_shallow_tree_is_exact(self, tmp_path):
        self._tree(tmp_path, MAX_SCAN_DEPTH - 1)
        size, truncated = DirectoryLister.compute_dir_size_info(str(tmp_path))
        assert size == 1024 * (MAX_SCAN_DEPTH - 1)
        assert truncated is False

    def test_deep_tree_is_lower_bound(self, tmp_path):
        self._tree(tmp_path, MAX_SCAN_DEPTH + 2)
        size, truncated = DirectoryLister.compute_dir_size_info(str(tmp_path))
        assert size == 1024 * (MAX_SCAN_DEPTH - 1)
        assert truncated is True
        assert DirectoryLister.compute_dir_size(str(tmp_path)) == size

    def test_trailing_separator_does_not_shift_depth(self, tmp_path):
        """``root.replace(path, "")`` miscounted depth when *path* ended with a separator."""
        self._tree(tmp_path, MAX_SCAN_DEPTH)
        with_sep = str(tmp_path) + os.sep
        expected = 1024 * (MAX_SCAN_DEPTH - 1)
        assert DirectoryLister.compute_dir_size(with_sep) == expected
        assert DirectoryLister.compute_dir_size(str(tmp_path)) == expected

    def test_missing_root_is_zero_and_not_a_lower_bound(self, tmp_path):
        assert DirectoryLister.compute_dir_size_info(str(tmp_path / "missing")) == (0, False)

    def test_symlinked_file_counts_its_target(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        target = tmp_path / "target.bin"
        target.write_bytes(b"x" * 300)
        _symlink_or_skip(target, root / "link.bin")

        assert DirectoryLister.compute_dir_size_info(str(root)) == (300, False)

    def test_symlinked_dir_is_neither_entered_nor_a_lower_bound(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        (root / "own.bin").write_bytes(b"x" * 10)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "big.bin").write_bytes(b"x" * 5000)
        _symlink_or_skip(outside, root / "link", target_is_directory=True)

        assert DirectoryLister.compute_dir_size_info(str(root)) == (10, False)

    def test_format_dir_size_marks_lower_bound_in_ascii(self):
        assert DirectoryLister.format_dir_size(3 * 1024, True) == ">= 3 KB"
        assert DirectoryLister.format_dir_size(3 * 1024, False) == "3 KB"
        assert DirectoryLister.format_dir_size(None, True) == "-"
        assert DirectoryLister.format_dir_size(5, True).isascii()

    def test_archive_paths_are_not_truncated(self, tmp_path):
        archive_path = tmp_path / "a.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("d/x.txt", "x")
        assert DirectoryLister.compute_dir_size_info(f"{archive_path}|/d") == (0, False)


def _symlink_or_skip(target, link, *, target_is_directory: bool = False) -> None:
    try:
        os.symlink(str(target), str(link), target_is_directory=target_is_directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this platform")


def _set_os_hidden(path, hidden: bool) -> None:
    """Set or clear the real OS-level hidden flag (Windows and macOS only)."""
    if os.name == "nt":
        import ctypes

        # FILE_ATTRIBUTE_HIDDEN / FILE_ATTRIBUTE_NORMAL
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2 if hidden else 0x80)
    else:
        import stat

        os.chflags(path, stat.UF_HIDDEN if hidden else 0)


class _StatCounter:
    """Counts Python-level ``os.stat``/``os.lstat`` calls (``os.path.getsize``,
    ``os.path.isdir``… all go through them). ``DirEntry`` methods do not: they
    answer from the directory scan or their own cached stat."""

    def __init__(self) -> None:
        self.calls = 0
        self._stat = os.stat
        self._lstat = os.lstat

    def stat(self, *args, **kwargs):
        self.calls += 1
        return self._stat(*args, **kwargs)

    def lstat(self, *args, **kwargs):
        self.calls += 1
        return self._lstat(*args, **kwargs)

    def __enter__(self):
        self._patches = [patch("os.stat", self.stat), patch("os.lstat", self.lstat)]
        for active in self._patches:
            active.start()
        return self

    def __exit__(self, *exc):
        for active in self._patches:
            active.stop()


class TestOneStatPerEntry:
    """Listing, indexing and sizing answer from the scan, not from extra
    per-entry system calls.

    The bound is "fewer calls than entries", not zero: tooling such as
    coverage may stat a source file the first time it traces it, while a
    per-entry regression costs at least one call per file.
    """

    def _folder(self, tmp_path, count=40):
        folder = tmp_path / "many"
        folder.mkdir()
        for i in range(count):
            (folder / f"f{i:02d}.txt").write_bytes(b"x" * (i + 1))
        return folder

    def test_listing_does_not_stat_each_entry_again(self, tmp_path):
        folder = self._folder(tmp_path)

        with _StatCounter() as counter, patch("dpg_navigator._platform.is_hidden") as path_based_hidden:
            entries = DirectoryLister.list_directory(str(folder))

        assert [e.size_bytes for e in entries] == list(range(1, 41))
        assert counter.calls < 40
        path_based_hidden.assert_not_called()

    def test_index_build_does_not_stat_each_entry_again(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        self._folder(root)
        index = DirectoryIndex()

        with _StatCounter() as counter, patch("dpg_navigator._platform.is_hidden") as path_based_hidden:
            index.build(str(root), generation=0, get_generation=lambda: 0)

        found = index.search("f")
        assert sorted(e.size_bytes for e in found) == list(range(1, 41))
        assert counter.calls < 40
        path_based_hidden.assert_not_called()

    def test_dir_size_does_not_stat_each_file_again(self, tmp_path):
        folder = self._folder(tmp_path)

        with _StatCounter() as counter:
            result = DirectoryLister.compute_dir_size_info(str(folder))

        assert result == (sum(range(1, 41)), False)
        assert counter.calls < 40

    def test_listing_reports_size_and_mtime_of_each_file(self, tmp_path):
        folder = self._folder(tmp_path, count=3)
        os.utime(folder / "f01.txt", (1_600_000_000, 1_600_000_000))

        entries = {e.name: e for e in DirectoryLister.list_directory(str(folder))}

        assert entries["f01.txt"].size_bytes == 2
        assert entries["f01.txt"].modified_time == pytest.approx(1_600_000_000, abs=2)

    @pytest.mark.skipif(
        os.name != "nt" and sys.platform != "darwin",
        reason="needs an OS-level hidden flag (NTFS attribute or macOS UF_HIDDEN)",
    )
    def test_os_hidden_flag_is_read_from_the_scan(self, tmp_path):
        (tmp_path / "visible.txt").write_text("x")
        hidden = tmp_path / "secret.txt"
        hidden.write_text("x")
        sub = tmp_path / "sub"
        sub.mkdir()
        nested_hidden = sub / "nested_secret.txt"
        nested_hidden.write_text("x")
        for path in (hidden, nested_hidden):
            _set_os_hidden(path, True)
        try:
            shown = DirectoryLister.list_directory(str(tmp_path))
            everything = DirectoryLister.list_directory(str(tmp_path), show_hidden=True)
            index = DirectoryIndex()
            index.build(str(tmp_path), generation=0, get_generation=lambda: 0)

            assert "secret.txt" not in {e.name for e in shown}
            assert next(e for e in everything if e.name == "secret.txt").is_hidden is True
            assert next(e for e in everything if e.name == "visible.txt").is_hidden is False
            assert index.search("nested_secret") == []
            assert [e.is_hidden for e in index.search("nested_secret", show_hidden=True)] == [True]
        finally:
            for path in (hidden, nested_hidden):
                _set_os_hidden(path, False)


class TestRemovedHelpers:
    def test_filesystem_has_no_short_md5(self):
        import dpg_navigator._filesystem as filesystem

        assert not hasattr(filesystem, "_short_md5")


class TestExtractPostWriteChecks:
    def test_rejects_when_written_size_exceeds_cap(self, tmp_path):
        archive_path = tmp_path / "sample.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/large.txt", "x" * 32)

        real_getinfo = zipfile.ZipFile.getinfo

        def getinfo(self, name):
            info = real_getinfo(self, name)
            info.file_size = 1
            return info

        try:
            with patch.object(zipfile.ZipFile, "getinfo", getinfo):
                extracted = DirectoryLister.extract_from_archive(
                    f"{archive_path}|/docs/large.txt",
                    max_size=8,
                )
            assert extracted is None
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_rejects_extracted_symlink(self, tmp_path):
        archive_path = tmp_path / "sample.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("link.txt", "hi")

        def extract_as_link(_zf, info, dest_root, _budget):
            dest = os.path.join(dest_root, info.filename)
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            try:
                os.symlink(str(tmp_path / "elsewhere.txt"), dest)
            except OSError:
                pytest.skip("symlink creation not permitted on this platform")
            return dest

        try:
            with patch("dpg_navigator.vfs._archive._extract_zip_member", extract_as_link):
                extracted = DirectoryLister.extract_from_archive(f"{archive_path}|/link.txt")
            assert extracted is None
        finally:
            DirectoryLister.cleanup_temp_files()


def _files_under(root) -> list[str]:
    return [os.path.join(r, f) for r, _dirs, files in os.walk(root) for f in files]


class TestSevenZipExtraction:
    """7z members stream through a budgeted ``py7zr.io.Py7zIO`` writer."""

    def test_extracts_nested_member_content(self, tmp_path):
        py7zr = pytest.importorskip("py7zr")
        archive_path = tmp_path / "sample.7z"
        payload = b"hello 7z " * 200
        with py7zr.SevenZipFile(archive_path, "w") as archive:
            archive.writestr(payload, "docs/readme.txt")
            archive.writestr(b"other", "docs/other.txt")

        try:
            extracted = DirectoryLister.extract_from_archive(f"{archive_path}|/docs/readme.txt")
            assert extracted is not None
            with open(extracted, "rb") as handle:
                assert handle.read() == payload
            # Only the requested member is materialized.
            assert [os.path.basename(p) for p in _files_under(DirectoryLister._session_temp_dir)] == ["readme.txt"]
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_streaming_budget_abort_leaves_no_file(self, tmp_path):
        py7zr = pytest.importorskip("py7zr")
        from dpg_navigator.vfs._archive import _extract_7z_member

        archive_path = tmp_path / "big.7z"
        with py7zr.SevenZipFile(archive_path, "w") as archive:
            archive.writestr(b"x" * 100_000, "big.bin")
        dest_root = tmp_path / "out"
        dest_root.mkdir()

        with py7zr.SevenZipFile(archive_path, "r") as archive, pytest.raises(OSError):
            _extract_7z_member(archive, "big.bin", "big.bin", str(dest_root), 1024)

        assert _files_under(dest_root) == []

    def test_budget_abort_through_public_api_leaves_no_file(self, tmp_path):
        """Metadata that under-reports the size is caught by the write budget."""
        py7zr = pytest.importorskip("py7zr")
        archive_path = tmp_path / "liar.7z"
        with py7zr.SevenZipFile(archive_path, "w") as archive:
            archive.writestr(b"x" * 100_000, "docs/big.txt")

        real_list = py7zr.SevenZipFile.list

        def lying_list(self):
            infos = real_list(self)
            for info in infos:
                info.uncompressed = 1
            return infos

        try:
            with patch.object(py7zr.SevenZipFile, "list", lying_list):
                extracted = DirectoryLister.extract_from_archive(
                    f"{archive_path}|/docs/big.txt",
                    max_size=1024,
                )
            assert extracted is None
            assert _files_under(DirectoryLister._session_temp_dir) == []
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_fallback_on_attribute_error_removes_partial_file(self, tmp_path):
        """An incompatible py7zr (AttributeError) falls back to a plain extract."""
        pytest.importorskip("py7zr")
        from dpg_navigator.vfs._archive import _extract_7z_member

        dest_root = tmp_path / "out"
        dest_root.mkdir()
        dest = dest_root / "a.txt"
        seen_partial: list[bool] = []

        class FakeArchive:
            def extract(self, targets, path, factory=None):
                if factory is not None:
                    writer = factory.create("a.txt")
                    writer.write(b"partial")
                    raise AttributeError("'Writer' object has no attribute 'seek'")
                seen_partial.append(dest.exists())
                dest.write_bytes(b"complete")

            def reset(self):
                pass

        result = _extract_7z_member(FakeArchive(), "a.txt", "a.txt", str(dest_root), 1024)

        assert result == str(dest)
        assert seen_partial == [False]
        assert dest.read_bytes() == b"complete"

    def test_fallback_budget_abort_removes_file(self, tmp_path):
        from dpg_navigator.vfs._archive import _extract_7z_member

        dest_root = tmp_path / "out"
        dest_root.mkdir()

        class OldArchive:
            def extract(self, targets, path, **kwargs):
                if "factory" in kwargs:
                    raise TypeError("unexpected keyword argument 'factory'")
                (dest_root / "a.txt").write_bytes(b"x" * 64)

        with pytest.raises(OSError):
            _extract_7z_member(OldArchive(), "a.txt", "a.txt", str(dest_root), 8)
        assert _files_under(dest_root) == []

    def test_fallback_error_removes_partial_file(self, tmp_path):
        from dpg_navigator.vfs._archive import _extract_7z_member

        dest_root = tmp_path / "out"
        dest_root.mkdir()

        class BrokenArchive:
            def extract(self, targets, path, **kwargs):
                (dest_root / "a.txt").write_bytes(b"half")
                raise RuntimeError("CRC error")

        with (
            patch("dpg_navigator.vfs._archive._make_7z_budget_factory", return_value=None),
            pytest.raises(RuntimeError),
        ):
            _extract_7z_member(BrokenArchive(), "a.txt", "a.txt", str(dest_root), None)
        assert _files_under(dest_root) == []

    def test_budget_writer_is_a_py7zio(self, tmp_path):
        py7zr_io = pytest.importorskip("py7zr.io")
        from dpg_navigator.vfs._archive import _make_7z_budget_factory

        factory = _make_7z_budget_factory(str(tmp_path / "w.bin"), 4)
        assert isinstance(factory, py7zr_io.WriterFactory)
        writer = factory.create("w.bin")
        try:
            assert isinstance(writer, py7zr_io.Py7zIO)
            assert writer.write(b"abcd") == 4
            assert writer.size() == 4
            writer.seek(0)
            assert writer.read() == b"abcd"
            writer.seek(0)
            assert writer.write(b"ab") == 2  # rewrite within budget is fine
            with pytest.raises(OSError):
                writer.write(b"xyz")
        finally:
            factory.close_all()


class TestZipSlipExtraction:
    """Traversal members must not be written outside the session extract root."""

    def _probe_name(self) -> str:
        return f"dpg_zipslip_{uuid.uuid4().hex}.txt"

    def _escaped_locations(self, probe: str) -> list[str]:
        session = DirectoryLister._session_temp_dir
        locations = [
            os.path.join(tempfile.gettempdir(), probe),
        ]
        if session:
            locations.append(os.path.join(session, probe))
            parent = os.path.dirname(session)
            locations.append(os.path.join(parent, probe))
        return locations

    def _assert_blocked(self, extracted: str | None, probe: str) -> None:
        assert extracted is None
        for path in self._escaped_locations(probe):
            assert not os.path.isfile(path), f"ZipSlip wrote {path}"

    def test_zip_dotdot_member_is_blocked(self, tmp_path):
        probe = self._probe_name()
        archive_path = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo(f"../{probe}"), b"pwned")

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/../{probe}",
            )
            self._assert_blocked(extracted, probe)
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_zip_nested_dotdot_member_is_blocked(self, tmp_path):
        probe = self._probe_name()
        archive_path = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo(f"foo/../../{probe}"), b"pwned")

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/foo/../../{probe}",
            )
            self._assert_blocked(extracted, probe)
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_zip_backslash_dotdot_member_is_blocked(self, tmp_path):
        probe = self._probe_name()
        member = f"..\\{probe}"
        archive_path = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo(member), b"pwned")

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/{member}",
            )
            self._assert_blocked(extracted, probe)
            assert not (tmp_path / probe).is_file()
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_resolve_archive_selection_reports_zipslip(self, tmp_path):
        probe = self._probe_name()
        archive_path = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr(zipfile.ZipInfo(f"../{probe}"), b"pwned")

        try:
            resolved, failed = resolve_archive_selection(
                [f"{archive_path}|/../{probe}"],
            )
            assert resolved == []
            assert failed == probe
            self._assert_blocked(None, probe)
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_7z_dotdot_member_is_blocked(self, tmp_path):
        py7zr = pytest.importorskip("py7zr")
        probe = self._probe_name()
        payload = tmp_path / "payload.txt"
        payload.write_bytes(b"pwned")
        archive_path = tmp_path / "evil.7z"
        with py7zr.SevenZipFile(archive_path, "w") as archive:
            archive.write(str(payload), f"../{probe}")

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/../{probe}",
            )
            self._assert_blocked(extracted, probe)
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_7z_backslash_dotdot_member_is_blocked(self, tmp_path):
        py7zr = pytest.importorskip("py7zr")
        probe = self._probe_name()
        payload = tmp_path / "payload.txt"
        payload.write_bytes(b"pwned")
        archive_path = tmp_path / "evil.7z"
        member = f"..\\{probe}"
        with py7zr.SevenZipFile(archive_path, "w") as archive:
            archive.write(str(payload), member)

        try:
            extracted = DirectoryLister.extract_from_archive(
                f"{archive_path}|/{member}",
            )
            self._assert_blocked(extracted, probe)
            assert not (tmp_path / probe).is_file()
        finally:
            DirectoryLister.cleanup_temp_files()


class TestResolveArchiveSelection:
    def test_keeps_plain_paths(self, tmp_path):
        local = str(tmp_path / "a.txt")
        resolved, failed = resolve_archive_selection([local, str(tmp_path / "b.txt")])
        assert failed is None
        assert resolved == [local, str(tmp_path / "b.txt")]

    def test_extracts_virtual_zip_member(self, tmp_path):
        archive_path = tmp_path / "sample.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/readme.txt", "hello")

        try:
            resolved, failed = resolve_archive_selection(
                [f"{archive_path}|/docs/readme.txt"],
            )
            assert failed is None
            assert len(resolved) == 1
            assert os.path.isfile(resolved[0])
            with open(resolved[0], encoding="utf-8") as handle:
                assert handle.read() == "hello"
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_returns_failed_name_when_oversized(self, tmp_path):
        archive_path = tmp_path / "large.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("docs/large.txt", "x" * 32)

        try:
            resolved, failed = resolve_archive_selection(
                [f"{archive_path}|/docs/large.txt"],
                max_size=8,
            )
            assert failed == "large.txt"
            assert resolved == []
        finally:
            DirectoryLister.cleanup_temp_files()

    def test_mixed_local_and_virtual(self, tmp_path):
        local = str(tmp_path / "local.txt")
        (tmp_path / "local.txt").write_text("ok")
        archive_path = tmp_path / "sample.zip"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("inner.txt", "zip")

        try:
            resolved, failed = resolve_archive_selection(
                [local, f"{archive_path}|/inner.txt"],
            )
            assert failed is None
            assert resolved[0] == local
            assert os.path.isfile(resolved[1])
            with open(resolved[1], encoding="utf-8") as handle:
                assert handle.read() == "zip"
        finally:
            DirectoryLister.cleanup_temp_files()


@pytest.fixture
def picker_tree(tmp_path):
    """``a.txt``, ``sub/`` with ``b.txt``, and ``pack.zip`` (``docs/c.txt``, ``top.txt``)."""
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b")
    with zipfile.ZipFile(tmp_path / "pack.zip", "w") as zf:
        zf.writestr("docs/c.txt", "c")
        zf.writestr("top.txt", "t")
    return tmp_path


_FILES = DialogMode.OPEN_FILES
_DIRS = DialogMode.OPEN_DIRS


class TestResolveSelectionOpenFiles:
    """OPEN_FILES returns existing files only; a typed folder is opened instead."""

    def test_selection_is_returned_and_wins_over_typed_name(self, picker_tree):
        a, b = str(picker_tree / "a.txt"), str(picker_tree / "sub" / "b.txt")
        outcome = resolve_selection([a, b], "ignored.txt", str(picker_tree), _FILES)
        assert outcome == SelectionOutcome(paths=(a, b))

    def test_selected_file_deleted_since_listing_is_reported(self, picker_tree):
        gone = str(picker_tree / "gone.txt")
        outcome = resolve_selection([gone], "", str(picker_tree), _FILES)
        assert outcome.paths == ()
        assert outcome.error == ("File not found", f"'{gone}' does not exist.")

    def test_selected_folder_is_rejected(self, picker_tree):
        sub = str(picker_tree / "sub")
        outcome = resolve_selection([sub], "", str(picker_tree), _FILES)
        assert outcome.paths == ()
        assert outcome.error == ("Not a file", f"'{sub}' is not a file.")

    def test_selected_archive_member_is_left_for_extraction(self, picker_tree):
        member = f"{picker_tree / 'pack.zip'}|/docs/c.txt"
        assert resolve_selection([member], "", str(picker_tree), _FILES) == SelectionOutcome(paths=(member,))

    def test_typed_existing_name_is_returned(self, picker_tree):
        outcome = resolve_selection([], "  a.txt ", str(picker_tree), _FILES)
        assert outcome == SelectionOutcome(paths=(os.path.join(str(picker_tree), "a.txt"),))

    def test_typed_missing_name_is_reported(self, picker_tree):
        outcome = resolve_selection([], "new.txt", str(picker_tree), _FILES)
        missing = os.path.join(str(picker_tree), "new.txt")
        assert outcome.paths == ()
        assert outcome.error == ("File not found", f"'{missing}' does not exist.")

    def test_typed_folder_name_is_opened(self, picker_tree):
        outcome = resolve_selection([], "sub", str(picker_tree), _FILES)
        assert outcome == SelectionOutcome(navigate_to=os.path.join(str(picker_tree), "sub"))

    def test_typed_absolute_file_is_normalized_and_returned(self, picker_tree):
        typed = f"{picker_tree}{os.sep}sub{os.sep}..{os.sep}a.txt"
        outcome = resolve_selection([], typed, str(picker_tree / "sub"), _FILES)
        assert outcome == SelectionOutcome(paths=(os.path.normpath(str(picker_tree / "a.txt")),))

    def test_typed_absolute_folder_is_opened(self, picker_tree):
        outcome = resolve_selection([], str(picker_tree / "sub"), str(picker_tree), _FILES)
        assert outcome == SelectionOutcome(navigate_to=str(picker_tree / "sub"))

    def test_typed_absolute_missing_path_is_reported(self, picker_tree):
        missing = str(picker_tree / "nowhere" / "x.txt")
        outcome = resolve_selection([], missing, str(picker_tree), _FILES)
        assert outcome.error == ("File not found", f"'{missing}' does not exist.")

    def test_invalid_typed_name_keeps_the_existing_validation(self, picker_tree):
        outcome = resolve_selection([], f"sub{os.sep}b.txt", str(picker_tree), _FILES)
        assert outcome.paths == ()
        assert outcome.error is not None
        assert outcome.error[0] == "Invalid file name"
        assert "path separator" in outcome.error[1]

    @pytest.mark.parametrize("typed", ["", "   "])
    def test_nothing_selected_or_typed_returns_nothing(self, picker_tree, typed):
        assert resolve_selection([], typed, str(picker_tree), _FILES) == SelectionOutcome()

    def test_typed_name_inside_an_archive_folder(self, picker_tree):
        archive = str(picker_tree / "pack.zip")
        current = f"{archive}|/docs"
        assert resolve_selection([], "c.txt", current, _FILES) == SelectionOutcome(paths=(f"{archive}|/docs/c.txt",))
        missing = resolve_selection([], "zzz.txt", current, _FILES)
        assert missing.error == ("File not found", f"'{archive}|/docs/zzz.txt' does not exist.")

    def test_typed_folder_inside_an_archive_is_opened(self, picker_tree):
        archive = str(picker_tree / "pack.zip")
        outcome = resolve_selection([], "docs", f"{archive}|/", _FILES)
        assert outcome == SelectionOutcome(navigate_to=f"{archive}|/docs")

    def test_typed_absolute_archive_paths(self, picker_tree):
        archive = str(picker_tree / "pack.zip")
        assert resolve_selection([], f"{archive}|/top.txt", str(picker_tree), _FILES) == SelectionOutcome(
            paths=(f"{archive}|/top.txt",)
        )
        assert resolve_selection([], f"{archive}|/", str(picker_tree), _FILES) == SelectionOutcome(
            navigate_to=f"{archive}|/"
        )
        missing_archive = f"{picker_tree / 'none.zip'}|/top.txt"
        assert resolve_selection([], missing_archive, str(picker_tree), _FILES).error is not None


class TestResolveSelectionOpenDirs:
    """OPEN_DIRS returns existing local folders only; nothing selected means the current one."""

    def test_nothing_selected_returns_current_folder(self, picker_tree):
        outcome = resolve_selection([], "", str(picker_tree), _DIRS)
        assert outcome == SelectionOutcome(paths=(str(picker_tree),))

    def test_current_folder_gone_is_reported(self, picker_tree):
        gone = str(picker_tree / "gone")
        outcome = resolve_selection([], "", gone, _DIRS)
        assert outcome.error == ("Folder not found", f"'{gone}' does not exist.")

    def test_selected_folders_are_returned(self, picker_tree):
        sub = str(picker_tree / "sub")
        assert resolve_selection([sub], "", str(picker_tree), _DIRS) == SelectionOutcome(paths=(sub,))

    def test_selected_file_is_rejected(self, picker_tree):
        a = str(picker_tree / "a.txt")
        assert resolve_selection([a], "", str(picker_tree), _DIRS).error == ("Not a folder", f"'{a}' is not a folder.")

    def test_typed_folder_is_returned(self, picker_tree):
        outcome = resolve_selection([], "sub", str(picker_tree), _DIRS)
        assert outcome == SelectionOutcome(paths=(os.path.join(str(picker_tree), "sub"),))

    def test_typed_file_or_missing_name_is_reported(self, picker_tree):
        a = os.path.join(str(picker_tree), "a.txt")
        assert resolve_selection([], "a.txt", str(picker_tree), _DIRS).error == (
            "Not a folder",
            f"'{a}' is not a folder.",
        )
        missing = os.path.join(str(picker_tree), "nope")
        assert resolve_selection([], "nope", str(picker_tree), _DIRS).error == (
            "Folder not found",
            f"'{missing}' does not exist.",
        )

    @pytest.mark.parametrize(
        ("selected", "typed", "current"),
        [
            pytest.param([], "", "{zip}|/docs", id="nothing-selected"),
            pytest.param(["{zip}|/docs"], "", "{zip}|/", id="selected"),
            pytest.param([], "docs", "{zip}|/", id="typed"),
            pytest.param([], "{zip}|/docs", "{root}", id="typed-absolute"),
        ],
    )
    def test_folders_inside_an_archive_cannot_be_returned(self, picker_tree, selected, typed, current):
        values = {"zip": str(picker_tree / "pack.zip"), "root": str(picker_tree)}
        outcome = resolve_selection(
            [path.format(**values) for path in selected],
            typed.format(**values),
            current.format(**values),
            _DIRS,
        )
        assert outcome == SelectionOutcome(error=ARCHIVE_FOLDER_ERROR)
        assert outcome.error == ("Not supported", "Folders inside an archive cannot be selected.")


class TestPolishCharacters:
    """Verify that files and directories with Polish diacritics
    (ą, ć, ę, ł, ń, ó, ś, ź, ż) are handled correctly."""

    def test_polish_file_listed(self, tmp_path):
        """File with Polish characters appears in listing."""
        (tmp_path / "zdjęcie.png").write_bytes(b"\x89PNG\x00")
        result = DirectoryLister.list_directory(str(tmp_path))
        names = [e.name for e in result]
        assert "zdjęcie.png" in names

    def test_polish_dir_listed(self, tmp_path):
        """Directory with Polish characters appears in listing."""
        (tmp_path / "Dokumenty źródłowe").mkdir()
        result = DirectoryLister.list_directory(str(tmp_path))
        names = [e.name for e in result]
        assert "Dokumenty źródłowe" in names

    def test_polish_file_entry_properties(self, tmp_path):
        """FileEntry preserves Polish characters in name and full_path."""
        (tmp_path / "łąka.txt").write_text("trawa")
        result = DirectoryLister.list_directory(str(tmp_path))
        entry = result[0]
        assert entry.name == "łąka.txt"
        assert entry.full_path == os.path.join(str(tmp_path), "łąka.txt")
        assert not entry.is_dir
        assert entry.size_bytes == len(b"trawa")

    def test_polish_dir_entry_properties(self, tmp_path):
        """Directory entry preserves Polish characters."""
        (tmp_path / "żółć").mkdir()
        result = DirectoryLister.list_directory(str(tmp_path))
        entry = result[0]
        assert entry.name == "żółć"
        assert entry.is_dir
        assert entry.full_path.endswith("żółć")

    def test_multiple_polish_names_sorted(self, tmp_path):
        """Polish-named entries are sorted correctly."""
        (tmp_path / "ćma.txt").write_text("c")
        (tmp_path / "ąkacja.txt").write_text("a")
        (tmp_path / "źrebak.txt").write_text("z")
        result = DirectoryLister.list_directory(str(tmp_path))
        names = [e.name.lower() for e in result]
        assert names == sorted(names)

    def test_search_query_polish(self, tmp_path):
        """Search query with Polish characters finds matching entries."""
        (tmp_path / "zdjęcie_wakacje.jpg").write_bytes(b"\xff\xd8")
        (tmp_path / "notatka.txt").write_text("abc")
        result = DirectoryLister.list_directory(
            str(tmp_path),
            search_query="zdjęcie",
        )
        assert len(result) == 1
        assert result[0].name == "zdjęcie_wakacje.jpg"

    def test_search_query_polish_case_insensitive(self, tmp_path):
        """Search with Polish chars is case-insensitive."""
        (tmp_path / "Łódź.txt").write_text("city")
        result = DirectoryLister.list_directory(
            str(tmp_path),
            search_query="łódź",
        )
        assert len(result) == 1
        assert result[0].name == "Łódź.txt"

    def test_polish_dir_with_files_inside(self, tmp_path):
        """Directory with Polish name containing files is listed correctly."""
        d = tmp_path / "Zdjęcia"
        d.mkdir()
        (d / "plaża.jpg").write_bytes(b"\xff\xd8")
        result = DirectoryLister.list_directory(str(tmp_path))
        entry = next(e for e in result if e.is_dir)
        assert entry.name == "Zdjęcia"

    def test_polish_dir_size(self, tmp_path):
        """show_dir_size works for directories with Polish names."""
        d = tmp_path / "ścieżka"
        d.mkdir()
        (d / "dane.txt").write_text("12345")  # 5 bytes
        size = VFSRegistry.get_provider(str(d)).get_size(str(d), is_dir=True, show_dir_size=True)
        assert size == 5

    def test_mixed_ascii_and_polish(self, tmp_path):
        """Mixed ASCII and Polish names coexist in listing."""
        (tmp_path / "readme.txt").write_text("hello")
        (tmp_path / "opis_główny.txt").write_text("cześć", encoding="utf-8")
        (tmp_path / "Katalog").mkdir()
        (tmp_path / "Różne").mkdir()
        result = DirectoryLister.list_directory(str(tmp_path))
        names = {e.name for e in result}
        assert names == {"Katalog", "Różne", "opis_główny.txt", "readme.txt"}

    def test_all_polish_diacritics_in_filename(self, tmp_path):
        """Filename containing all Polish diacritics is handled."""
        name = "ąćęłńóśźż_ĄĆĘŁŃÓŚŹŻ.txt"
        (tmp_path / name).write_text("test")
        result = DirectoryLister.list_directory(str(tmp_path))
        assert result[0].name == name

    def test_filter_with_polish_filename(self, tmp_path):
        """File filter works correctly with Polish-named files."""
        (tmp_path / "pióro.py").write_text("code")
        (tmp_path / "książka.txt").write_text("text")
        result = DirectoryLister.list_directory(
            str(tmp_path),
            file_filter=".py",
        )
        files = [e for e in result if not e.is_dir]
        assert len(files) == 1
        assert files[0].name == "pióro.py"


# ── DirectoryIndex ─────────────────────────────────────────────


@pytest.fixture
def nested_tree(tmp_path):
    """Create a directory tree for index tests.

    Structure:
        tmp_path/
        ├── root_file.txt     (5 bytes)
        ├── sub_a/
        │   ├── report.py     (4 bytes)
        │   └── deep/
        │       └── data.csv  (3 bytes)
        └── sub_b/
            └── readme.md     (6 bytes)
    """
    (tmp_path / "root_file.txt").write_text("hello")
    sa = tmp_path / "sub_a"
    sa.mkdir()
    (sa / "report.py").write_text("code")
    deep = sa / "deep"
    deep.mkdir()
    (deep / "data.csv").write_text("1,2")
    sb = tmp_path / "sub_b"
    sb.mkdir()
    (sb / "readme.md").write_text("readme")
    return tmp_path


class TestDirectoryIndex:
    def _build_sync(self, index, root, max_depth=INDEX_SCAN_DEPTH):
        """Build index synchronously for testing."""
        gen = 0
        index.build(root, gen, lambda: gen, max_depth=max_depth)

    def test_not_ready_before_build(self):
        idx = DirectoryIndex()
        assert not idx.ready

    def test_ready_after_build(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        assert idx.ready
        assert idx.root == str(nested_tree)

    def test_search_finds_nested_file(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("report")
        assert len(results) == 1
        assert results[0].name == "report.py"

    def test_search_finds_deep_file(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("data")
        assert len(results) == 1
        assert results[0].name == "data.csv"

    def test_search_case_insensitive(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("README")
        assert len(results) == 1
        assert results[0].name == "readme.md"

    def test_search_empty_query_returns_empty(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        assert idx.search("") == []

    def test_search_no_match(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        assert idx.search("zzz_nonexistent") == []

    def test_search_not_ready_returns_empty(self, nested_tree):
        idx = DirectoryIndex()
        assert idx.search("report") == []

    def test_excludes_root_level_entries(self, nested_tree):
        """Index should NOT contain entries from root dir (depth=0)."""
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("root_file")
        assert len(results) == 0

    def test_includes_subdirectories(self, nested_tree):
        """Index should contain sub-directory entries (sub_a, sub_b, deep)."""
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("deep")
        assert len(results) == 1
        assert results[0].is_dir

    def test_file_filter(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("re", file_filter=".py")
        files = [e for e in results if not e.is_dir]
        for f in files:
            assert f.name.endswith(".py")

    def test_dirs_only(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        results = idx.search("sub", dirs_only=True)
        for r in results:
            assert r.is_dir

    def test_max_results_limit(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        for i in range(20):
            (sub / f"match_{i}.txt").write_text("x")
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        results = idx.search("match", max_results=5)
        assert len(results) == 5

    def test_invalidate(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        assert idx.ready
        idx.invalidate()
        assert not idx.ready
        assert idx.search("report") == []

    def test_is_stale(self, nested_tree):
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        assert not idx.is_stale(ttl=60.0)
        assert idx.is_stale(ttl=0.0)

    def test_wall_clock_jump_does_not_age_the_index(self, nested_tree):
        """The index age is measured on the monotonic clock, so setting the
        system clock an hour ahead must not make a fresh index stale."""
        idx = DirectoryIndex()
        self._build_sync(idx, str(nested_tree))
        with patch("time.time", return_value=time.time() + 3600):
            assert not idx.is_stale(ttl=60.0)

    def test_hidden_dir_not_descended_by_default(self, tmp_path):
        """Contents of hidden dirs are absent unless show_hidden is set."""
        secret = tmp_path / ".secret"
        secret.mkdir()
        (secret / "needle.txt").write_text("x")

        idx = DirectoryIndex()
        idx.build(str(tmp_path), 0, lambda: 0)  # show_hidden defaults to False
        assert idx.search("needle", show_hidden=False) == []
        assert idx.search("needle", show_hidden=True) == []

    def test_hidden_dir_descended_with_show_hidden(self, tmp_path):
        """With show_hidden=True the walker recurses into hidden dirs."""
        secret = tmp_path / ".secret"
        secret.mkdir()
        (secret / "needle.txt").write_text("x")

        idx = DirectoryIndex()
        idx.build(str(tmp_path), 0, lambda: 0, show_hidden=True)
        results = idx.search("needle", show_hidden=True)
        assert len(results) == 1
        assert results[0].name == "needle.txt"

    def test_symlinked_dir_not_followed(self, tmp_path):
        """A symlinked directory must not let the index escape the root."""
        target = tmp_path / "target"
        target.mkdir()
        (target / "escaped.txt").write_text("x")
        root = tmp_path / "root"
        root.mkdir()
        try:
            os.symlink(str(target), str(root / "link"), target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            pytest.skip("symlink creation not permitted on this platform")

        idx = DirectoryIndex()
        idx.build(str(root), 0, lambda: 0, show_hidden=True)
        # The symlink target's contents live outside `root` and must not appear.
        assert idx.search("escaped") == []

    def test_caps_entries_and_keeps_partial(self, tmp_path):
        """The index stops at INDEX_MAX_ENTRIES but keeps the partial result."""
        sub = tmp_path / "sub"
        sub.mkdir()
        for i in range(6):
            (sub / f"f{i}.txt").write_text("x")

        idx = DirectoryIndex()
        with patch("dpg_navigator._filesystem.INDEX_MAX_ENTRIES", 3):
            idx.build(str(tmp_path), 0, lambda: 0)

        assert idx.ready
        assert len(idx._entries) == 3

    def test_cancellation_via_generation(self, nested_tree):
        """Build should abort when generation changes mid-scan."""
        gen = [0]
        idx = DirectoryIndex()
        # Build with generation mismatch after start
        gen[0] = 0

        def changing_gen():
            gen[0] += 1  # increment every check — cancels immediately
            return gen[0]

        idx.build(str(nested_tree), 0, changing_gen)
        # Index should NOT be ready (cancelled)
        assert not idx.ready

    def test_rebuild_replaces_old_entries(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "old.txt").write_text("old")
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        assert len(idx.search("old")) == 1

        # Modify filesystem and rebuild
        (sub / "old.txt").unlink()
        (sub / "new.txt").write_text("new")
        self._build_sync(idx, str(tmp_path))
        assert len(idx.search("old")) == 0
        assert len(idx.search("new")) == 1

    def test_permission_error_skipped(self, tmp_path):
        """Directories that raise PermissionError are silently skipped."""
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "ok.txt").write_text("ok")
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        assert len(idx.search("ok")) == 1

    def test_hidden_files_excluded_by_default(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / ".secret").write_text("hidden")
        (sub / "visible.txt").write_text("visible")
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        assert len(idx.search("secret", show_hidden=False)) == 0
        assert len(idx.search("secret", show_hidden=True)) == 1

    def test_results_sorted_dirs_first(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "match_file.txt").write_text("f")
        (sub / "match_dir").mkdir()
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        results = idx.search("match")
        assert len(results) == 2
        assert results[0].is_dir
        assert not results[1].is_dir

    def test_depth_limit_respected(self, tmp_path):
        """Files beyond max_depth should NOT appear in the index."""
        current = tmp_path
        for i in range(5):
            current = current / f"d{i}"
        current.mkdir(parents=True)
        (current / "deep_file.txt").write_text("deep")

        # Shallow search
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path), max_depth=2)
        assert len(idx.search("deep_file")) == 0

        # Deep enough search
        idx2 = DirectoryIndex()
        self._build_sync(idx2, str(tmp_path), max_depth=10)
        assert len(idx2.search("deep_file")) == 1

    def test_polish_characters(self, tmp_path):
        sub = tmp_path / "katalog"
        sub.mkdir()
        (sub / "zdjęcie.png").write_bytes(b"\x89PNG")
        idx = DirectoryIndex()
        self._build_sync(idx, str(tmp_path))
        results = idx.search("zdjęcie")
        assert len(results) == 1
        assert results[0].name == "zdjęcie.png"
