"""Archive extraction safety: hostile member names, per-member layout, solid 7z work.

Audit 1.0.0rc1 items A-1 (UNC/absolute ZIP member names) and B-5 (members
overwriting each other, unbounded decoding before a member in a solid 7z).
"""

from __future__ import annotations

import builtins
import logging
import ntpath
import os
import posixpath
import zipfile
from types import SimpleNamespace
from typing import Any

import pytest

from dpg_navigator._filesystem import DirectoryLister, resolve_archive_selection
from dpg_navigator.vfs import _archive
from dpg_navigator.vfs._archive import (
    _extract_7z_member,
    _is_unsafe_member_name,
    _member_dest,
    _solid_prefix_bytes,
)

_HOST = "attacker.invalid"  # RFC 2606: never resolves


@pytest.fixture(autouse=True)
def _clean_session_temp():
    DirectoryLister.cleanup_temp_files()
    yield
    DirectoryLister.cleanup_temp_files()


@pytest.fixture
def fs_spy(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> list[tuple[str, str]]:
    """Record (and block) filesystem calls on a path that names the attacker host.

    Paths below the test's own ``tmp_path`` are local and pass through, like
    every other path. A recorded call never reaches the real function, so a
    regression fails the test without any network traffic.
    """
    calls: list[tuple[str, str]] = []
    local = os.path.normcase(os.path.abspath(str(tmp_path)))

    def wrap(label: str, func: Any) -> Any:
        def spy(path: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                text = os.fsdecode(path)
            except TypeError:
                text = ""
            if _HOST in text and not os.path.normcase(text).startswith(local):
                calls.append((label, text))
                raise OSError(f"test blocked {label}({text!r})")
            return func(path, *args, **kwargs)

        return spy

    # On Windows os.path *is* ntpath (on POSIX, posixpath): patch each module once.
    for module in {id(m): m for m in (os.path, ntpath, posixpath)}.values():
        for name in ("realpath", "exists", "lexists", "isfile", "isdir", "islink"):
            monkeypatch.setattr(module, name, wrap(f"{module.__name__}.{name}", getattr(module, name)))
    monkeypatch.setattr(os, "makedirs", wrap("os.makedirs", os.makedirs))
    monkeypatch.setattr(os, "replace", wrap("os.replace", os.replace))
    monkeypatch.setattr(builtins, "open", wrap("open", builtins.open))
    return calls


def _zip(path: Any, members: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(zipfile.ZipInfo(name), data)
    return str(path)


def _files_under(root: str | None) -> list[str]:
    if not root:
        return []
    return [os.path.join(r, f) for r, _dirs, files in os.walk(root) for f in files]


class TestUnsafeMemberName:
    @pytest.mark.parametrize(
        "name",
        [
            f"//{_HOST}/share/x.txt",
            f"\\\\{_HOST}\\share\\x.txt",
            "\\\\?\\C:\\x.txt",
            "\\\\.\\pipe\\x",
            "/etc/passwd",
            "\\Windows\\x.txt",
            "C:rel.txt",
            "C:/abs.txt",
            "c:\\abs.txt",
            "dir/C:x.txt",
            "dir\\D:\\x.txt",
        ],
    )
    def test_unsafe(self, name: str) -> None:
        assert _is_unsafe_member_name(name)

    @pytest.mark.parametrize(
        "name",
        ["x.txt", "docs/readme.txt", "dir\\inner.txt", "v1..2/a", "ab:c.txt", "net/xt_TCPMSS.c", ".hidden"],
    )
    def test_safe(self, name: str) -> None:
        assert not _is_unsafe_member_name(name)

    def test_member_dest_uses_only_the_base_name(self, tmp_path) -> None:
        root = str(tmp_path)
        assert _member_dest(root, "a/b/c.txt") == os.path.join(root, "c.txt")
        assert _member_dest(root, "a\\b\\c.txt") == os.path.join(root, "c.txt")
        for bad in ("dir/C:x", "dir/..", "dir/.", "", "/"):
            with pytest.raises(OSError):
                _member_dest(root, bad)


class TestUncMemberNames:
    """A-1: a member named ``//host/share/x`` must never reach the filesystem."""

    @pytest.mark.parametrize("stored", [f"//{_HOST}/share/x.txt", f"\\\\{_HOST}\\share\\x.txt"])
    def test_zip_unc_member_is_refused_without_touching_host(self, tmp_path, fs_spy, stored) -> None:
        archive = _zip(tmp_path / "evil.zip", {stored: b"pwned"})
        # The listing form (what the explorer table navigates to) ...
        assert DirectoryLister.extract_from_archive(f"{archive}|/{_HOST}/share/x.txt") is None
        # ... and the stored form (what the archive preview table passes on a click).
        assert DirectoryLister.extract_from_archive(f"{archive}|/{stored}") is None
        assert fs_spy == []
        assert _files_under(DirectoryLister._session_temp_dir) == []

    def test_resolve_selection_reports_unc_member(self, tmp_path, fs_spy) -> None:
        archive = _zip(tmp_path / "evil.zip", {f"//{_HOST}/share/x.txt": b"pwned"})
        resolved, failed = resolve_archive_selection([f"{archive}|/{_HOST}/share/x.txt"])
        assert resolved == []
        assert failed == "x.txt"
        assert fs_spy == []

    def test_unc_and_absolute_members_are_not_listed(self, tmp_path) -> None:
        archive = _zip(
            tmp_path / "evil.zip",
            {
                f"//{_HOST}/share/x.txt": b"1",
                "/abs.txt": b"2",
                "C:rel.txt": b"3",
                "C:/drive.txt": b"4",
                "ok.txt": b"5",
            },
        )
        names = {e.name for e in DirectoryLister.list_directory(f"{archive}|/", show_hidden=True)}
        assert names == {"ok.txt"}

    @pytest.mark.parametrize("stored", ["/abs.txt", "C:rel.txt", "C:/drive.txt", "sub/C:x.txt"])
    def test_zip_absolute_or_drive_member_is_refused(self, tmp_path, stored) -> None:
        archive = _zip(tmp_path / "evil.zip", {stored: b"pwned", "rel.txt": b"own"})
        assert DirectoryLister.extract_from_archive(f"{archive}|/{stored}") is None
        assert _files_under(DirectoryLister._session_temp_dir) == []
        # A safe neighbour still extracts with its own bytes.
        extracted = DirectoryLister.extract_from_archive(f"{archive}|/rel.txt")
        assert extracted is not None
        with open(extracted, "rb") as handle:
            assert handle.read() == b"own"

    def test_7z_unc_member_is_refused_without_touching_host(self, tmp_path, monkeypatch, fs_spy) -> None:
        py7zr = pytest.importorskip("py7zr")
        archive = tmp_path / "evil.7z"
        # py7zr refuses to *write* absolute names; a hostile tool would not.
        with monkeypatch.context() as patch_writer:
            patch_writer.setattr(py7zr.py7zr, "check_archive_path", lambda _name: True, raising=False)
            with py7zr.SevenZipFile(archive, "w") as writer:
                writer.writestr(b"pwned", f"//{_HOST}/share/x.txt")
        # Force the plain-extract fallback too: it joins the stored name.
        monkeypatch.setattr(_archive, "_make_7z_budget_factory", lambda _dest, _budget: None)
        extracted = DirectoryLister.extract_from_archive(f"{archive}|/{_HOST}/share/x.txt")
        assert extracted is None
        assert fs_spy == []
        names = {e.name for e in DirectoryLister.list_directory(f"{archive}|/", show_hidden=True)}
        assert _HOST not in names

    def test_7z_fallback_never_joins_an_unsafe_stored_name(self, tmp_path, fs_spy) -> None:
        """Defence in depth: the helper alone never builds a path from such a name."""
        dest_root = tmp_path / "out"

        class OldArchive:
            def extract(self, targets: list[str], path: str, **kwargs: Any) -> None:
                if "factory" in kwargs:
                    raise TypeError("unexpected keyword argument 'factory'")
                # py7zr drops the leading slashes and writes below *path*.
                out = os.path.join(path, *targets[0].lstrip("/").split("/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with open(out, "wb") as handle:
                    handle.write(b"payload")

        try:
            _extract_7z_member(OldArchive(), f"//{_HOST}/share/x.txt", "x.txt", str(dest_root), None)
        except OSError:
            pass
        assert fs_spy == []


class TestPerMemberLayout:
    """B-5a: every member is extracted into its own directory."""

    def test_case_variants_do_not_overwrite_each_other(self, tmp_path) -> None:
        archive = _zip(tmp_path / "linux.zip", {"net/xt_TCPMSS.c": b"upper", "net/xt_tcpmss.c": b"lower"})
        first = DirectoryLister.extract_from_archive(f"{archive}|/net/xt_TCPMSS.c")
        second = DirectoryLister.extract_from_archive(f"{archive}|/net/xt_tcpmss.c")
        assert first is not None and second is not None
        assert os.path.basename(first) == "xt_TCPMSS.c"
        assert os.path.basename(second) == "xt_tcpmss.c"
        assert os.path.dirname(first) != os.path.dirname(second)
        assert os.path.isfile(first) and os.path.isfile(second)
        with open(first, "rb") as handle:
            assert handle.read() == b"upper"
        with open(second, "rb") as handle:
            assert handle.read() == b"lower"

    def test_selection_of_case_variants_returns_both_files(self, tmp_path) -> None:
        archive = _zip(tmp_path / "linux.zip", {"net/xt_TCPMSS.c": b"upper", "net/xt_tcpmss.c": b"lower"})
        resolved, failed = resolve_archive_selection([f"{archive}|/net/xt_TCPMSS.c", f"{archive}|/net/xt_tcpmss.c"])
        assert failed is None
        assert len(set(resolved)) == 2
        contents = []
        for path in resolved:
            with open(path, "rb") as handle:
                contents.append(handle.read())
        assert contents == [b"upper", b"lower"]

    def test_7z_case_variants_do_not_overwrite_each_other(self, tmp_path) -> None:
        py7zr = pytest.importorskip("py7zr")
        archive = tmp_path / "linux.7z"
        with py7zr.SevenZipFile(archive, "w") as writer:
            writer.writestr(b"upper", "net/xt_TCPMSS.c")
            writer.writestr(b"lower", "net/xt_tcpmss.c")
        first = DirectoryLister.extract_from_archive(f"{archive}|/net/xt_TCPMSS.c")
        second = DirectoryLister.extract_from_archive(f"{archive}|/net/xt_tcpmss.c")
        assert first is not None and second is not None and first != second
        with open(first, "rb") as handle:
            assert handle.read() == b"upper"
        with open(second, "rb") as handle:
            assert handle.read() == b"lower"

    def test_layout_is_archive_then_member_then_base_name(self, tmp_path) -> None:
        archive = _zip(tmp_path / "sample.zip", {"docs/deep/readme.txt": b"hi"})
        extracted = DirectoryLister.extract_from_archive(f"{archive}|/docs/deep/readme.txt")
        assert extracted is not None
        session = os.path.realpath(DirectoryLister._session_temp_dir or "")
        rel = os.path.relpath(extracted, session).split(os.sep)
        assert len(rel) == 3
        archive_dir, member_dir, base = rel
        assert len(archive_dir) == 8 and len(member_dir) == 16
        assert base == "readme.txt"
        # Extracting again reuses the same place.
        assert DirectoryLister.extract_from_archive(f"{archive}|/docs/deep/readme.txt") == extracted


def _solid_7z(path: Any, members: list[tuple[str, bytes]]) -> str:
    py7zr = pytest.importorskip("py7zr")
    with py7zr.SevenZipFile(path, "w") as writer:
        for name, data in members:
            writer.writestr(data, name)
    return str(path)


class TestSolid7zPrefixCap:
    """B-5b: refuse members that sit behind too much data in their solid block."""

    def test_member_behind_large_prefix_is_refused(self, tmp_path, monkeypatch, caplog) -> None:
        archive = _solid_7z(tmp_path / "bomb.7z", [("zeros.bin", b"\0" * (256 * 1024)), ("small.txt", b"hello")])
        monkeypatch.setattr(_archive, "SEVEN_Z_SOLID_PREFIX_MAX_BYTES", 64 * 1024)
        with caplog.at_level(logging.WARNING, logger="dpg_navigator.vfs._archive"):
            assert DirectoryLister.extract_from_archive(f"{archive}|/small.txt") is None
        assert "decompressed before it" in caplog.text
        assert _files_under(DirectoryLister._session_temp_dir) == []
        # The first member has nothing before it.
        assert DirectoryLister.extract_from_archive(f"{archive}|/zeros.bin") is not None

    def test_member_within_cap_extracts(self, tmp_path, monkeypatch) -> None:
        archive = _solid_7z(tmp_path / "ok.7z", [("zeros.bin", b"\0" * (256 * 1024)), ("small.txt", b"hello")])
        monkeypatch.setattr(_archive, "SEVEN_Z_SOLID_PREFIX_MAX_BYTES", 256 * 1024)
        extracted = DirectoryLister.extract_from_archive(f"{archive}|/small.txt")
        assert extracted is not None
        with open(extracted, "rb") as handle:
            assert handle.read() == b"hello"

    def test_other_folders_do_not_count(self, tmp_path, monkeypatch) -> None:
        py7zr = pytest.importorskip("py7zr")
        archive = tmp_path / "multi.7z"
        with py7zr.SevenZipFile(archive, "w") as writer:
            writer.writestr(b"A" * 4096, "a.txt")
        with py7zr.SevenZipFile(archive, "a") as writer:  # appending starts a new folder
            writer.writestr(b"B" * 16, "b.txt")
        with py7zr.SevenZipFile(archive, "r") as reader:
            if reader.header.main_streams.unpackinfo.numfolders != 2:
                pytest.skip("this py7zr appended into the existing folder")
            assert _solid_prefix_bytes(reader, "b.txt") == 0
            assert _solid_prefix_bytes(reader, "a.txt") == 0
        monkeypatch.setattr(_archive, "SEVEN_Z_SOLID_PREFIX_MAX_BYTES", 100)
        extracted = DirectoryLister.extract_from_archive(f"{archive}|/b.txt")
        assert extracted is not None
        with open(extracted, "rb") as handle:
            assert handle.read() == b"B" * 16

    def test_prefix_counts_members_before_target_in_its_folder(self, tmp_path) -> None:
        py7zr = pytest.importorskip("py7zr")
        archive = _solid_7z(
            tmp_path / "solid.7z",
            [("a.bin", b"a" * 1000), ("b.bin", b"b" * 300), ("c.bin", b"c" * 7)],
        )
        with py7zr.SevenZipFile(archive, "r") as reader:
            assert _solid_prefix_bytes(reader, "a.bin") == 0
            assert _solid_prefix_bytes(reader, "b.bin") == 1000
            assert _solid_prefix_bytes(reader, "c.bin") == 1300
            assert _solid_prefix_bytes(reader, "missing.bin") == 0


def _member(name: str, size: int, folder: Any = None, empty: bool = False) -> SimpleNamespace:
    return SimpleNamespace(filename=name, uncompressed=size, folder=folder, emptystream=empty)


class TestSolidPrefixModel:
    """``_solid_prefix_bytes`` against hand-built archive models."""

    def test_without_folder_information_counts_everything_before(self) -> None:
        listed = [SimpleNamespace(filename=n, uncompressed=s) for n, s in [("a", 10), ("b", 20), ("c", 1)]]
        archive = SimpleNamespace(list=lambda: listed)
        assert _solid_prefix_bytes(archive, "c") == 30

    def test_empty_target_in_one_folder_counts_everything_before(self) -> None:
        folder = object()
        files = [_member("a", 10, folder), _member("b", 20, folder), _member("e", 0, None, empty=True)]
        assert _solid_prefix_bytes(SimpleNamespace(files=files), "e") == 30

    def test_empty_target_with_several_folders_decodes_nothing(self) -> None:
        one, two = object(), object()
        files = [_member("a", 10, one), _member("b", 20, two), _member("e", 0, None, empty=True)]
        assert _solid_prefix_bytes(SimpleNamespace(files=files), "e") == 0

    def test_duplicate_names_count_up_to_the_last_one(self) -> None:
        folder = object()
        files = [_member("dup", 5, folder), _member("x", 100, folder), _member("dup", 7, folder)]
        assert _solid_prefix_bytes(SimpleNamespace(files=files), "dup") == 105
