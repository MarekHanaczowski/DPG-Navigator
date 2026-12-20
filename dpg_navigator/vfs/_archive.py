"""Archive filesystem provider for ZIP and 7z."""

from __future__ import annotations

import datetime
import fnmatch
import hashlib
import logging
import ntpath
import os
import zipfile
from collections.abc import Collection
from typing import Any

from .._preview_limits import ARCHIVE_EXTRACT_MAX_BYTES, PDF_PREVIEW_MAX_BYTES
from .._preview_registry import SEVEN_Z_EXTS, ZIP_EXTS
from .._types import FileEntry
from ._base import VFSProvider
from ._paths import is_within_directory, split_archive_path

_log = logging.getLogger(__name__)

_py7zr: Any
try:
    import py7zr as _py7zr
except Exception:
    _py7zr = None

SEVEN_Z_SOLID_PREFIX_MAX_BYTES: int = ARCHIVE_EXTRACT_MAX_BYTES
"""Most uncompressed bytes a 7z extract may decode *before* the requested member.

7z stores members in solid blocks (folders) that only decode from their
start, so reaching a small member decompresses every member stored before it
in the same block. The extract budget caps the member itself; this caps the
work spent getting to it (a 153 KB archive holding 1 GiB of zeros before a
5-byte file took 5.2 s). It equals ``ARCHIVE_EXTRACT_MAX_BYTES``: reaching a
member may cost at most as much as extracting the largest member accepted.
"""


def _short_md5(data: bytes, length: int = 8) -> str:
    """Return a *length*-char MD5 hex digest for non-cryptographic naming."""
    return hashlib.md5(data, usedforsecurity=False).hexdigest()[:length]


def _normalize_member_name(name: str) -> str:
    """Return a stored member name with ``/`` separators and no outer slashes.

    This is the form the listing shows and virtual paths carry.
    """
    return name.replace("\\", "/").strip("/")


def _is_unsafe_member_name(name: str) -> bool:
    """True when a member name is absolute or carries a drive or UNC prefix.

    Joined to a directory, such a name replaces the directory instead of
    going below it, and on Windows ``//host/share/x`` then makes any
    ``realpath``/``exists``/``open`` connect to that host (and send the
    user's NTLM credentials). Windows rules apply on every platform, because
    an archive written anywhere can be opened on Windows: a leading ``/`` or
    ``\\`` (root-relative or UNC), whatever ``os.path.isabs`` calls absolute,
    and any segment that starts with a drive (``C:x``, ``dir/C:/x``).
    """
    if name.startswith(("/", "\\")) or os.path.isabs(name):
        return True
    return any(ntpath.splitdrive(segment)[0] for segment in name.replace("\\", "/").split("/"))


def _member_key(internal_path: str) -> str:
    """Directory name for one member: a digest of its normalized path, case kept.

    Every member is extracted into its own directory, so names that collide
    on a case-insensitive filesystem (``xt_TCPMSS.c``/``xt_tcpmss.c``) never
    overwrite each other.
    """
    return _short_md5(internal_path.encode("utf-8", "surrogatepass"), 16)


def _member_dest(dest_root: str, member_name: str) -> str:
    """Return the file path of *member_name* inside its own *dest_root*.

    Only the member's base name is joined, so no directory part of the stored
    name reaches the filesystem. A base name that could still leave
    *dest_root* (a drive such as ``C:x``) raises ``OSError``.
    """
    base = _normalize_member_name(member_name).rsplit("/", 1)[-1]
    if base in ("", ".", "..") or _is_unsafe_member_name(base):
        raise OSError(f"Refusing unsafe archive member name: {member_name!r}")
    return os.path.join(dest_root, base)


class ArchiveVFSProvider(VFSProvider):
    """Virtual paths inside ZIP and 7z: ``archive_path|/inner/dir``."""

    def is_valid_path(self, path: str) -> bool:
        return split_archive_path(path) is not None

    def list_dir(
        self,
        path: str,
        show_hidden: bool = False,
        dirs_only: bool = False,
        file_filter: str = ".*",
        search_query: str = "",
        show_dir_size: bool = False,
    ) -> list[FileEntry]:
        entries: list[FileEntry] = []

        split = split_archive_path(path)
        if split is None:
            return entries

        archive_path = split[0]
        internal_dir = split[1].replace("\\", "/").strip("/")

        if not os.path.isfile(archive_path):
            return entries

        ext = os.path.splitext(archive_path)[1].lower()
        is_zip = ext in ZIP_EXTS
        is_7z = ext in SEVEN_Z_EXTS

        if not is_zip and not is_7z:
            return entries

        seen_names = set()

        def _add_entry(item_name: str, is_d: bool, size: int | None, mtime: float) -> None:
            if item_name in seen_names:
                return
            hidden = item_name.startswith(".")
            if hidden and not show_hidden:
                return
            if not is_d and dirs_only:
                return
            if search_query and search_query.lower() not in item_name.lower():
                return

            bypass_filter = file_filter.lower() in (ZIP_EXTS | SEVEN_Z_EXTS)
            if (
                not is_d
                and file_filter != ".*"
                and not bypass_filter
                and not fnmatch.fnmatch(item_name.lower(), f"*{file_filter.lower()}")
            ):
                return

            seen_names.add(item_name)
            item_internal_path = f"{internal_dir}/{item_name}" if internal_dir else item_name

            entries.append(
                FileEntry(
                    name=item_name,
                    full_path=f"{archive_path}|/{item_internal_path}",
                    is_dir=is_d,
                    size_bytes=size,
                    modified_time=mtime,
                    is_hidden=hidden,
                )
            )

        try:
            if is_zip:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for info in zf.infolist():
                        # Normalize like the 7z branch so members stored with
                        # backslash separators list (and later extract) as
                        # nested paths instead of flat unextractable names.
                        # Names extraction refuses (``..``, absolute, drive or
                        # UNC) are not listed either.
                        p = _normalize_member_name(info.filename)
                        if _has_dotdot_segment(p) or _is_unsafe_member_name(info.filename):
                            continue
                        if internal_dir and not p.startswith(internal_dir + "/"):
                            continue
                        rel_p = p[len(internal_dir) + 1 :] if internal_dir else p
                        if not rel_p:
                            continue
                        if "/" in rel_p:
                            child_dir_name = rel_p.split("/")[0]
                            dt = info.date_time
                            try:
                                ts = datetime.datetime(*dt).timestamp()
                            except Exception:
                                ts = 0.0
                            _add_entry(child_dir_name, True, None, ts)
                        else:
                            is_d = info.is_dir()
                            dt = info.date_time
                            try:
                                ts = datetime.datetime(*dt).timestamp()
                            except Exception:
                                ts = 0.0
                            _add_entry(rel_p, is_d, info.file_size, ts)

            elif is_7z:
                if _py7zr is None:
                    _log.warning("py7zr is not installed, cannot list .7z archive")
                    return entries
                with _py7zr.SevenZipFile(archive_path, "r") as z:
                    for info in z.list():
                        p = _normalize_member_name(info.filename)
                        if _has_dotdot_segment(p) or _is_unsafe_member_name(info.filename):
                            continue
                        if internal_dir and not p.startswith(internal_dir + "/"):
                            continue
                        rel_p = p[len(internal_dir) + 1 :] if internal_dir else p
                        if not rel_p:
                            continue
                        if "/" in rel_p:
                            child_dir_name = rel_p.split("/")[0]
                            ts = info.creationtime.timestamp() if info.creationtime else 0.0
                            _add_entry(child_dir_name, True, None, ts)
                        else:
                            is_d = info.is_directory
                            ts = info.creationtime.timestamp() if info.creationtime else 0.0
                            _add_entry(rel_p, is_d, info.uncompressed, ts)

        except Exception as e:
            _log.error("Failed to list archive %s: %s", archive_path, e)

        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def get_size(self, path: str, is_dir: bool, show_dir_size: bool) -> int | None:
        """Return ``None`` because archive directory sizes are not computed."""
        return None

    def extract_file(
        self,
        virtual_path: str,
        temp_root: str,
        max_size: int | None = None,
        allow_large_extensions: Collection[str] = (),
    ) -> str | None:
        """Extract one member to ``temp_root/<archive>/<member>/<base name>``.

        Returns ``None`` for members that are missing, directories, encrypted,
        over the budget, named with ``..``, an absolute path, a drive or a UNC
        prefix, or (7z) stored after more than
        :data:`SEVEN_Z_SOLID_PREFIX_MAX_BYTES` of data in their solid block.
        """
        split = split_archive_path(virtual_path)
        if split is None:
            return None

        try:
            archive_path = split[0]
            internal_path = _normalize_member_name(split[1])
            if _has_dotdot_segment(internal_path):
                _log.warning("Refusing archive member with '..' segment: %s", internal_path)
                return None
            if not internal_path:
                return None
            if _is_unsafe_member_name(internal_path):
                _log.warning("Refusing archive member with an absolute, drive or UNC name: %r", internal_path)
                return None

            if not os.path.isfile(archive_path):
                return None

            ext = os.path.splitext(archive_path)[1].lower()
            is_zip = ext in ZIP_EXTS
            is_7z = ext in SEVEN_Z_EXTS

            if not is_zip and not is_7z:
                return None

            allowed_large_exts = {item.lower() for item in allow_large_extensions}
            budget = _extract_budget(internal_path, max_size, allowed_large_exts)

            def _is_oversized(size: int | None) -> bool:
                return budget is not None and size is not None and size > budget

            # Every member gets its own directory, named after its normalized
            # path: temp_root/<archive>/<member>/<base name>. Members whose
            # names collide on the host filesystem (case variants on NTFS)
            # cannot overwrite each other, and the caller still gets a path
            # ending in the member's own file name.
            member_root = os.path.join(temp_root, _short_md5(archive_path.encode()), _member_key(internal_path))

            extracted_path = ""
            real_root = ""

            if is_zip:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    info = _zip_member_info(zf, internal_path)
                    if info is None:
                        return None
                    # Checked on the stored name before any path is built:
                    # ``//host/share/x`` normalizes to a harmless-looking
                    # ``host/share/x`` (audit A-1).
                    if _is_unsafe_member_name(info.filename):
                        _log.warning("Refusing archive member with an absolute, drive or UNC name: %r", info.filename)
                        return None
                    if info.flag_bits & 0x1:
                        _log.warning("Encrypted ZIP not supported for preview: %s", archive_path)
                        return None
                    if info.is_dir():
                        return None
                    if _is_oversized(info.file_size):
                        _log.warning("Archive member exceeds preview size limit: %s", internal_path)
                        return None
                    real_root = _prepare_member_root(member_root, internal_path)
                    if not real_root:
                        return None
                    extracted_path = _extract_zip_member(zf, info, member_root, budget)
            elif is_7z:
                if _py7zr is None:
                    _log.warning("py7zr is not installed, cannot extract from .7z")
                    return None
                with _py7zr.SevenZipFile(archive_path, "r") as z:
                    needs_password = getattr(z, "needs_password", None)
                    encrypted = False
                    if callable(needs_password):
                        try:
                            encrypted = bool(needs_password())
                        except Exception:
                            encrypted = False
                    if encrypted:
                        _log.warning("Encrypted 7z not supported for preview: %s", archive_path)
                        return None
                    target_info = _pick_member(z.list(), internal_path)
                    if target_info is None:
                        return None
                    if _is_unsafe_member_name(target_info.filename):
                        _log.warning(
                            "Refusing archive member with an absolute, drive or UNC name: %r", target_info.filename
                        )
                        return None
                    if _is_oversized(target_info.uncompressed):
                        _log.warning("Archive member exceeds preview size limit: %s", internal_path)
                        return None
                    prefix = _solid_prefix_bytes(z, target_info.filename)
                    if prefix > SEVEN_Z_SOLID_PREFIX_MAX_BYTES:
                        _log.warning(
                            "Refusing 7z member %s: %d bytes would be decompressed before it (limit %d)",
                            internal_path,
                            prefix,
                            SEVEN_Z_SOLID_PREFIX_MAX_BYTES,
                        )
                        return None
                    real_root = _prepare_member_root(member_root, internal_path)
                    if not real_root:
                        return None
                    extracted_path = _extract_7z_member(
                        z,
                        target_info.filename,
                        internal_path,
                        member_root,
                        budget,
                    )

            return _finalize_extracted_member(
                extracted_path,
                real_root,
                internal_path,
                budget,
            )
        except Exception as e:
            _log.error("Failed to extract from archive %s: %s", virtual_path, e)

        return None


def _extract_budget(internal_path: str, max_size: int | None, allowed_large_exts: set[str]) -> int | None:
    """Return the write budget for a member; large-allowlist still has a hard cap.

    An allowlisted extension raises a small *max_size* to the bounded
    large-preview cap (``PDF_PREVIEW_MAX_BYTES``) — it never removes the
    budget entirely, so a crafted member cannot bypass the cap (audit A4-10).
    """
    ext = os.path.splitext(internal_path)[1].lower()
    if ext in allowed_large_exts:
        if max_size is None:
            return PDF_PREVIEW_MAX_BYTES
        return max(max_size, PDF_PREVIEW_MAX_BYTES)
    return max_size


def _has_dotdot_segment(normalized_path: str) -> bool:
    """True when a normalized (forward-slash) member path contains a ``..`` segment."""
    return any(segment == ".." for segment in normalized_path.split("/"))


def _zip_member_info(zf: zipfile.ZipFile, internal_path: str) -> zipfile.ZipInfo | None:
    """Look up a ZIP member by its normalized (forward-slash) name.

    Listing normalizes ``\\`` to ``/``, so a member stored with backslash
    separators must be found by comparing normalized names — a plain
    ``getinfo`` would raise ``KeyError`` for it.
    """
    try:
        return zf.getinfo(internal_path)
    except KeyError:
        pass
    picked: zipfile.ZipInfo | None = _pick_member(zf.infolist(), internal_path)
    return picked


def _pick_member(members: Any, internal_path: str) -> Any:
    """Return the first member whose normalized name is *internal_path*.

    A member with a safe stored name wins over one that normalizes to the same
    path from an absolute, drive or UNC name; the unsafe one is returned only
    when it is the sole match, so the caller can refuse it by name.
    """
    unsafe = None
    for member in members:
        if _normalize_member_name(member.filename) != internal_path:
            continue
        if not _is_unsafe_member_name(member.filename):
            return member
        if unsafe is None:
            unsafe = member
    return unsafe


def _prepare_member_root(member_root: str, internal_path: str) -> str:
    """Create a member's own directory and return its resolved path.

    Returns ``""`` when the member's file would resolve outside it. Only
    paths built from *member_root* and the checked base name reach the
    filesystem here.
    """
    os.makedirs(member_root, exist_ok=True)
    real_root = os.path.realpath(member_root)
    target = os.path.realpath(_member_dest(member_root, internal_path))
    if not is_within_directory(target, real_root):
        _log.warning("ZipSlip attempt blocked: %s", internal_path)
        return ""
    return real_root


def _solid_prefix_bytes(archive: Any, archive_name: str) -> int:
    """Uncompressed bytes py7zr decodes before it reaches *archive_name*.

    py7zr decodes a solid folder from its start: every member stored before
    the target in the same folder is decompressed for its CRC check, while
    folders without a target are skipped. Members are listed in storage
    order, so the members before the target in its folder are the ones listed
    before it with the same ``folder``. All members with the target's stored
    name are extracted, so the count runs up to the last of them.

    An empty target has no folder. In a one-folder archive py7zr still checks
    every member before it; with several folders it decodes nothing. When
    the archive model has no folder information, every member listed before
    the target counts: an upper bound.
    """
    files = getattr(archive, "files", None)
    members = list(files) if files is not None else list(archive.list())
    matches = [index for index, member in enumerate(members) if member.filename == archive_name]
    if not matches:
        return 0
    has_folders = all(hasattr(member, "folder") for member in members)
    target_folders = {
        id(folder) for folder in (getattr(members[i], "folder", None) for i in matches) if folder is not None
    }
    if has_folders and not target_folders:
        all_folders = {id(member.folder) for member in members if member.folder is not None}
        if len(all_folders) > 1:
            return 0
    total = 0
    for member in members[: matches[-1]]:
        if getattr(member, "emptystream", False):
            continue
        folder = getattr(member, "folder", None)
        if target_folders and folder is not None and id(folder) not in target_folders:
            continue
        total += int(member.uncompressed or 0)
    return total


def _unlink_quiet(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _extract_zip_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest_root: str, budget: int | None) -> str:
    """Stream a ZIP member to ``dest_root/<base name>``; abort past the write budget.

    The stored name supplies only its base name (see :func:`_member_dest`),
    never a directory part, a drive or a UNC prefix.
    """
    dest = _member_dest(dest_root, info.filename)
    os.makedirs(dest_root, exist_ok=True)
    if os.path.islink(dest) or os.path.isdir(dest):
        raise OSError("Refusing to extract over a non-regular path")
    written = 0
    try:
        with zf.open(info, "r") as src, open(dest, "wb") as out:
            while True:
                chunk = src.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if budget is not None and written > budget:
                    raise OSError("Archive member exceeds extract budget")
                out.write(chunk)
    except BaseException:
        # Covers the budget abort *and* stream failures (bad CRC, truncated
        # data, disk errors): never leave a partial write behind. The ``with``
        # has already closed both handles, so the unlink works on Windows.
        _unlink_quiet(dest)
        raise
    return dest


def _extract_7z_member(
    archive: Any,
    archive_name: str,
    internal_path: str,
    dest_root: str,
    budget: int | None,
) -> str:
    """Extract one 7z member to ``dest_root/<base name>``, within the write budget.

    The streaming path hands py7zr a ``WriterFactory`` whose writers subclass
    ``py7zr.io.Py7zIO`` and enforce *budget* on every ``write``. py7zr
    releases without that API (``ImportError``) or with an incompatible one
    (``TypeError``/``AttributeError`` from the ``factory=`` call) fall back to
    a plain on-disk extract followed by a size check. Any failure removes the
    partial file before the exception propagates.
    """
    dest = _member_dest(dest_root, internal_path)
    os.makedirs(dest_root, exist_ok=True)
    if os.path.islink(dest) or os.path.isdir(dest):
        raise OSError("Refusing to extract over a non-regular path")

    writer_factory = _make_7z_budget_factory(dest, budget)
    if writer_factory is not None:
        try:
            archive.extract(targets=[archive_name], path=dest_root, factory=writer_factory)
        except _BudgetExceeded:
            writer_factory.close_all()
            _unlink_quiet(dest)
            raise
        except (TypeError, AttributeError) as exc:
            # The installed py7zr does not accept or drive our writer; retry
            # through the plain extract path below.
            writer_factory.close_all()
            _unlink_quiet(dest)
            _log.debug("py7zr factory extract unavailable, using fallback: %s", exc)
        except BaseException:
            writer_factory.close_all()
            _unlink_quiet(dest)
            raise
        else:
            writer_factory.close_all()
            if writer_factory.created:
                return dest
            # No writer was requested (e.g. an empty member); let the
            # fallback materialize it on disk.
        if hasattr(archive, "reset"):
            archive.reset()

    # py7zr writes under the member's raw stored name. extract_file refuses
    # absolute, drive and UNC names before it gets here; never build a path
    # from one in case another caller does not.
    raw_dest = dest if _is_unsafe_member_name(archive_name) else os.path.join(dest_root, archive_name)
    try:
        archive.extract(targets=[archive_name], path=dest_root)
        # py7zr writes under the member's *raw* stored name, which may have
        # directory parts or normalize differently (e.g. a literal backslash
        # on POSIX). Move it to the computed dest so the budget check below
        # and the finalize checks always see the payload.
        if not os.path.exists(dest) and os.path.lexists(raw_dest):
            os.replace(raw_dest, dest)
        if budget is not None and os.path.isfile(dest) and os.path.getsize(dest) > budget:
            raise _BudgetExceeded("Archive member exceeds extract budget")
    except BaseException:
        _unlink_quiet(dest)
        if os.path.isfile(raw_dest) and not os.path.islink(raw_dest):
            _unlink_quiet(raw_dest)
        raise
    return dest


class _BudgetExceeded(OSError):
    """Raised when an archive member writes past its extract budget."""


def _make_7z_budget_factory(dest: str, budget: int | None) -> Any:
    """Return a py7zr ``WriterFactory`` writing *dest* under *budget*.

    Returns ``None`` when the installed py7zr has no ``py7zr.io`` writer API
    (releases older than the ``factory=`` extract keyword).
    """
    try:
        from py7zr.io import Py7zIO, WriterFactory
    except Exception:
        return None

    class _BudgetWriter(Py7zIO):  # type: ignore[misc]
        """File-backed ``Py7zIO`` that refuses writes past *budget*."""

        def __init__(self) -> None:
            self._fp = open(dest, "w+b")  # noqa: SIM115 — closed by close()/close_all()
            self._size = 0

        def write(self, s: bytes | bytearray) -> int:
            end = self._fp.tell() + len(s)
            if budget is not None and end > budget:
                raise _BudgetExceeded("Archive member exceeds extract budget")
            written = self._fp.write(s)
            self._size = max(self._size, self._fp.tell())
            return written

        def read(self, size: int | None = None) -> bytes:
            return self._fp.read(-1 if size is None else size)

        def seek(self, offset: int, whence: int = 0) -> int:
            return self._fp.seek(offset, whence)

        def flush(self) -> None:
            self._fp.flush()

        def size(self) -> int:
            return self._size

        def seekable(self) -> bool:
            return True

        def close(self) -> None:
            if not self._fp.closed:
                self._fp.close()

    class _BudgetFactory(WriterFactory):  # type: ignore[misc]
        def __init__(self) -> None:
            self.writers: list[_BudgetWriter] = []

        @property
        def created(self) -> bool:
            return bool(self.writers)

        def create(self, filename: str) -> _BudgetWriter:
            # Only the requested target is registered with a writer, so a
            # second create() (duplicate member names) replaces the first.
            self.close_all()
            writer = _BudgetWriter()
            self.writers.append(writer)
            return writer

        def close_all(self) -> None:
            for writer in self.writers:
                writer.close()

    return _BudgetFactory()


def _finalize_extracted_member(
    extracted_path: str,
    real_root: str,
    internal_path: str,
    max_size: int | None,
) -> str | None:
    """Reject symlinks, escaped paths, and members larger than *max_size*."""
    if not extracted_path:
        return None
    if os.path.islink(extracted_path):
        _log.warning("Archive member is a symlink: %s", internal_path)
        _unlink_quiet(extracted_path)
        return None
    if not os.path.exists(extracted_path) or os.path.isdir(extracted_path):
        return None
    final = os.path.realpath(extracted_path)
    if not is_within_directory(final, real_root):
        _log.warning("Extracted path escaped archive temp root: %s", internal_path)
        _unlink_quiet(extracted_path)
        return None
    if max_size is not None:
        try:
            actual = os.path.getsize(final)
        except OSError:
            return None
        if actual > max_size:
            _log.warning("Archive member exceeds preview size limit after extract: %s", internal_path)
            _unlink_quiet(final)
            return None
    return os.path.abspath(final)
