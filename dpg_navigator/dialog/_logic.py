"""GUI-free file-dialog business logic.

Navigation, listing, debounced search, background index build, and
directory-size jobs. Never imports DearPyGui; talks to the UI through
injected callbacks (``refresh_ui_cb``, ``show_error_cb``, …).
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

from .._filesystem import (
    DirectoryIndex,
    DirectoryLister,
    is_archive_virtual_path,
    split_archive_path,
    validate_folder_name,
)
from .._job_manager import JobManager
from .._types import DialogConfig, DialogMode, FileEntry
from ._state import DialogState

_SEARCH_DEBOUNCE = 0.3


class DialogLogic:
    """GUI-free navigation, listing, search, and background-task logic."""

    def __init__(
        self,
        state: DialogState,
        config: DialogConfig,
        refresh_ui_cb: Callable[[list[FileEntry], int], None],
        show_error_cb: Callable[[str, str], None],
        update_path_input_cb: Callable[[str], None],
        update_size_cell_cb: Callable[[str, str], None],
        *,
        navigated_cb: Callable[[str], None] | None = None,
    ) -> None:
        self.state = state
        self.config = config
        self.refresh_ui = refresh_ui_cb
        self.show_error = show_error_cb
        self.update_path_input = update_path_input_cb
        self.update_size_cell = update_size_cell_cb
        # Called with the new folder after every successful navigation, on
        # the thread that navigated (a DearPyGui callback, or show()).
        self.navigated = navigated_cb

        self._dir_index = DirectoryIndex()
        # Serializes every publish of listing/search results with the two
        # events that make a result stale: a generation bump (navigation,
        # refresh) and a newer typed query (``_search_seq``). A worker checks
        # its ticket, stores ``_local_entries`` and notifies the UI as one
        # step, so neither event can slip in between.
        # Never held while listing a directory or searching the index. The UI
        # callback does run under it (hence re-entrant); the order is this
        # lock, then the dialog's own UI lock -- never the reverse.
        self._entries_lock = threading.RLock()
        self._local_entries: list[FileEntry] = []
        self._search_seq = 0  # ticket of the latest typed query
        self._local_seq = 0  # ticket ``_local_entries`` was published under

    def go_back(self) -> None:
        """Pop the previous directory from the history stack."""
        while self.state.history:
            prev = self.state.history.pop()
            self.state.history_index = len(self.state.history) - 1
            if prev == self.state.current_dir:
                continue
            self.state.is_navigating_history = True
            try:
                self.navigate_to(prev)
            finally:
                self.state.is_navigating_history = False
            return

    def go_up(self) -> None:
        """Navigate to the parent directory or archive member directory."""
        split = split_archive_path(self.state.current_dir)
        if split is not None:
            archive_path = split[0]
            virtual_path = split[1].replace("\\", "/").strip("/")
            if not virtual_path:
                self.navigate_to(os.path.dirname(archive_path))
            else:
                parent_virtual = os.path.dirname(virtual_path).replace("\\", "/")
                if parent_virtual in (".", "/"):
                    parent_virtual = ""
                self.navigate_to(f"{archive_path}|/{parent_virtual}")
        else:
            parent = os.path.dirname(self.state.current_dir)
            if parent != self.state.current_dir:
                self.navigate_to(parent)

    def navigate_to(self, path: str) -> None:
        """Validate a path, update navigation state, and refresh the listing."""
        split = split_archive_path(path)
        if split is not None:
            archive_path = split[0]
            virtual_inner = split[1].replace("\\", "/").strip("/")
            if os.path.isabs(archive_path):
                resolved_archive = os.path.normpath(archive_path)
            else:
                current_split = split_archive_path(self.state.current_dir)
                if current_split is not None:
                    base = os.path.dirname(current_split[0])
                else:
                    base = self.state.current_dir
                resolved_archive = os.path.normpath(os.path.join(base, archive_path))
            if not os.path.isfile(resolved_archive):
                self.show_error(
                    "Path not found",
                    f"The archive '{resolved_archive}' does not exist or is not a file.",
                )
                self.update_path_input(self.state.current_dir)
                return
            resolved = f"{resolved_archive}|/{virtual_inner}" if virtual_inner else f"{resolved_archive}|/"
            self._enter(resolved)
            return

        resolved = (
            os.path.normpath(path)
            if os.path.isabs(path)
            else os.path.normpath(os.path.join(self.state.current_dir, path))
        )
        if not os.path.isdir(resolved):
            self.show_error(
                "Path not found",
                f"The path '{resolved}' does not exist or is not a directory.",
            )
            self.update_path_input(self.state.current_dir)
            return

        try:
            with os.scandir(resolved):
                pass
        except PermissionError as e:
            self.show_error(
                "Permission denied",
                f"Cannot open the folder because access is denied.\n\n{e}",
            )
            self.update_path_input(self.state.current_dir)
            return
        except OSError as e:
            self.show_error("Error", f"Cannot access the folder.\n\n{e}")
            self.update_path_input(self.state.current_dir)
            return

        self._enter(resolved)

    def _enter(self, path: str) -> None:
        """Make the validated *path* the current folder and list it.

        Every navigation (folder, parent, back, path box, sidebar, archive)
        ends here, so ``navigated`` sees each one exactly once.
        """
        self.state.navigate(path)
        if self.navigated is not None:
            self.navigated(path)
        self.refresh_listing()

    def _create_new_folder(self, name: str) -> None:
        """Create a validated folder in the current local directory."""
        name = name.strip()
        if not name:
            self.show_error("Invalid name", "Folder name cannot be empty.")
            return

        if is_archive_virtual_path(self.state.current_dir):
            self.show_error("Not supported", "Cannot create folders inside an archive.")
            return

        error = validate_folder_name(name, self.state.current_dir)
        if error:
            self.show_error("Invalid folder name", error)
            return

        new_path = os.path.join(self.state.current_dir, name)

        try:
            os.makedirs(new_path, exist_ok=False)
            self.refresh_listing()
        except FileExistsError:
            self.show_error("Folder exists", f"A folder named '{name}' already exists.")
        except OSError as e:
            self.show_error("Error", f"Could not create folder.\n\n{e}")

    def refresh_listing(self, search_query: str = "") -> None:
        """Refresh the current directory listing and optional size jobs."""
        self.cancel_background_tasks()
        self.state.search_query = search_query

        entries = DirectoryLister.list_directory(
            self.state.current_dir,
            show_hidden=self.config.show_hidden,
            dirs_only=(self.config.mode == DialogMode.OPEN_DIRS),
            file_filter=self.state.current_filter,
            search_query=search_query,
            show_dir_size=False,
        )
        self._publish_local_entries(entries, self.state.index_generation, self._search_seq)

        if self.config.search_subfolders and not search_query and not is_archive_virtual_path(self.state.current_dir):
            self.start_index_build()

    def _is_current(self, gen: int, seq: int) -> bool:
        """Whether a ``(generation, query ticket)`` pair is still the latest.

        Binding only while ``_entries_lock`` is held. An unlocked call is an
        early-out that the locked publish repeats.
        """
        return gen == self.state.index_generation and seq == self._search_seq

    def _publish_local_entries(self, entries: list[FileEntry], gen: int, seq: int) -> bool:
        """Store *entries* as the local listing and show them, unless stale.

        Returns ``False`` (storing and showing nothing) when a navigation or
        refresh bumped the generation, or a newer query was typed, since the
        caller started.
        """
        with self._entries_lock:
            if not self._is_current(gen, seq):
                return False
            self._local_entries = entries
            self._local_seq = seq
            self.refresh_ui(entries, gen)
            return True

    def cancel_background_tasks(self) -> None:
        """Invalidate pending searches, index builds, and size computations."""
        with self._entries_lock:
            self.state.bg_generation += 1
            self.state.index_generation += 1
        self._dir_index.invalidate()
        if self.state.search_debounce_timer:
            JobManager.cancel_timer(self.state.search_debounce_timer)
            self.state.search_debounce_timer = None

    def trigger_search(self, query: str) -> None:
        """Debounce shallow search and optionally append deep-search results."""
        if self.state.search_debounce_timer:
            JobManager.cancel_timer(self.state.search_debounce_timer)
        # Cancelling the timer cannot stop a search that already left the
        # debounce and is listing on a worker. The new ticket is what keeps
        # that older query from publishing over this one.
        with self._entries_lock:
            self.state.search_query = query
            self._search_seq += 1
            seq = self._search_seq
        gen = self.state.index_generation
        self.state.search_debounce_timer = JobManager.schedule_timer(
            _SEARCH_DEBOUNCE,
            self._run_search,
            args=(query, gen, seq),
        )

    def _run_search(self, query: str, gen: int, seq: int) -> None:
        """List the current folder for *query* and publish the result.

        Runs on a worker once the debounce expires. *gen* and *seq* are the
        generation and query ticket captured when the query was typed; the
        result is dropped if either has moved on since. A subfolder search
        follows when that option is on.
        """
        if not self._is_current(gen, seq):
            return
        entries = DirectoryLister.list_directory(
            self.state.current_dir,
            show_hidden=self.config.show_hidden,
            dirs_only=(self.config.mode == DialogMode.OPEN_DIRS),
            file_filter=self.state.current_filter,
            search_query=query,
            show_dir_size=False,
        )
        if not self._publish_local_entries(entries, gen, seq):
            return

        if query and self.config.search_subfolders:
            self._perform_deep_search(query, gen, seq)

    def _perform_deep_search(self, query: str, gen: int, seq: int) -> None:
        """Show subfolder index hits for *query* below its local listing.

        Called right after that listing was published, and again by the index
        build when it finishes for a query typed while it was still running.
        Does nothing when the index is not ready, covers another folder, or
        finds nothing the local listing does not already show.
        """
        if (
            not self._is_current(gen, seq)
            or not self._dir_index.ready
            or self._dir_index.root != self.state.current_dir
        ):
            return
        deep_results = self._dir_index.search(
            query,
            file_filter=self.state.current_filter,
            dirs_only=(self.config.mode == DialogMode.OPEN_DIRS),
            show_hidden=self.config.show_hidden,
        )
        # The merge is built outside the lock from one snapshot of the local
        # listing (the list is replaced, never mutated in place) and shown
        # only if that snapshot is still the listing of this very query.
        local_entries = self._local_entries
        local_paths = {entry.full_path for entry in local_entries}
        extra = [entry for entry in deep_results if entry.full_path not in local_paths]
        if not extra:
            return

        separator = FileEntry(
            name="\0deep_sep",
            full_path="",
            is_dir=False,
            size_bytes=None,
            modified_time=0.0,
            is_hidden=False,
        )
        merged = list(local_entries) + [separator] + extra
        with self._entries_lock:
            # ``_local_seq`` rejects an index replay that ran for a query whose
            # own listing is still in its debounce; the identity check rejects
            # a snapshot that was replaced while the merge was being built.
            if self._is_current(gen, seq) and self._local_seq == seq and self._local_entries is local_entries:
                self.refresh_ui(merged, gen)

    def start_index_build(self) -> None:
        """Build the recursive search index in a cancellable background task."""
        gen = self.state.index_generation
        root = self.state.current_dir
        if is_archive_virtual_path(root):
            return

        def _build() -> None:
            if gen != self.state.index_generation:
                return
            self._dir_index.build(
                root,
                generation=gen,
                get_generation=lambda: self.state.index_generation,
                show_hidden=self.config.show_hidden,
            )
            # A query typed while the index was still building ran its deep
            # search against a not-ready index and got nothing; replay it now.
            with self._entries_lock:
                query = self.state.search_query
                seq = self._search_seq
            if gen == self.state.index_generation and query and root == self.state.current_dir:
                self._perform_deep_search(query, gen, seq)

        JobManager.submit(_build)

    def start_size_computation(self, paths: list[str] | None = None) -> None:
        """Compute visible directory sizes asynchronously and cache the results."""
        gen = self.state.bg_generation
        if paths is None:
            paths = [entry.full_path for entry in self._local_entries if entry.is_dir]
        if not paths:
            return

        def _compute() -> None:
            for path in paths:
                if gen != self.state.bg_generation:
                    break
                size, truncated = DirectoryLister.compute_dir_size_info(path)
                if truncated:
                    self.state.size_truncated.add(path)
                else:
                    self.state.size_truncated.discard(path)
                self.state.size_cache[path] = (size, time.monotonic())
                self.update_size_cell(path, DirectoryLister.format_dir_size(size, truncated))

        JobManager.submit(_compute)

    def set_search_subfolders(self, enabled: bool) -> None:
        """Enable or disable recursive subfolder search.

        When turning the option off, the background index is invalidated and
        the current listing is refreshed immediately so deep-search rows
        disappear. When turning it on, a cancellable index build is started
        unless a fresh index (younger than ``INDEX_TTL``) for the current
        folder is already ready.
        """
        self.config.search_subfolders = enabled
        if enabled:
            # Rebuild when there is no index for this folder or it is older
            # than INDEX_TTL (files may have changed since it was built).
            if self._dir_index.is_stale() or self._dir_index.root != self.state.current_dir:
                self.start_index_build()
            if self.state.search_query:
                self.trigger_search(self.state.search_query)
            return

        with self._entries_lock:
            self.state.index_generation += 1
        self._dir_index.invalidate()
        if self.state.search_debounce_timer:
            JobManager.cancel_timer(self.state.search_debounce_timer)
            self.state.search_debounce_timer = None
        self.refresh_listing(self.state.search_query)
