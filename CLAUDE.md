# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`dpg-navigator` — a file/directory picker widget for [DearPyGui](https://github.com/hoffstadt/DearPyGui) with a rich preview panel (images, PDF, Word, Excel, PowerPoint, Markdown, HTML, CSV, SQLite, fonts, archives, source code as text). Installable library; import root is `dpg_navigator`. Supports Python 3.10–3.14, Windows/Linux/macOS. Version is `__version__` in `dpg_navigator/__init__.py` (currently a `1.0.0b*` beta).

## Commands

```bash
pip install -e ".[dev]"          # dev install (pulls in the [all] preview extras)

python -m ruff check .           # lint (E9,F,W,I,B,UP,SIM; target py310)
python -m ruff format --check .  # format gate (same as CI)
python -m mypy                   # package type check via [tool.mypy] files= (every CI Python)
                                 # flags include disallow_untyped_defs, warn_return_any, disallow_any_generics
python -m pytest -q              # run the unit test suite
python -m pytest -q --cov=dpg_navigator --cov-report=term-missing
                                 # coverage gate on pure loaders/VFS/dialog logic (fail_under=75)
pre-commit install               # git hooks: ruff + format + mypy (Python >= 3.10, venv active)
pre-commit run --all-files       # same checks on the whole tree
pytest dpg_navigator/tests/test_filesystem.py::test_name   # single test

python demo.py                   # launch the interactive demo dialog (needs a display)
python benchmarks/benchmark_heavy_paths.py --profile default --iterations 3
```

Integration tests (real DearPyGui + GPU/display) are **not** collected by a normal `pytest` run. They are gated behind an env var:

```bash
DPG_INTEGRATION=1 pytest -m integration           # needs a display
xvfb-run -a env DPG_INTEGRATION=1 pytest -m integration   # headless Linux
# GitHub Actions runs the same suite under xvfb as a required CI job.
# Sandbox-less runners also need DPG_CHROME_NO_SANDBOX=1 and (for HTML
# smoke) DPG_CHROME_BIN pointing at chrome-headless-shell — html2image
# uses Chrome's ``--screenshot`` CLI, which hangs on full Chrome for Testing.
```

Integration tests share **one** DearPyGui context per session (`_dpg_context` in `tests/integration/conftest.py`; tests take the `dpg_viewport` fixture). Never call `dpg.create_context()`/`destroy_context()` in a test: a second context in the same process segfaults under xvfb with software GL (issue #14, fixed by `4ea9c18`). Each test destroys only the dialogs it created.

### Release / tooling notes (don't trip on these)

- **Version** lives in `dpg_navigator/__init__.py` as `__version__` (hatchling reads it via regex). Bump it there for a release.
- **Do not pin `python_version` in `[tool.mypy]`.** It's deliberately unpinned so mypy targets the running interpreter and matches each version's third-party stubs (numpy's PEP 695 `type` aliases only parse on newer Python). Pinning breaks stub parsing on newer CI runners.
- pytest writes temp dirs under `.pytest_tmp/` (`--basetemp` in `pyproject.toml`); that's why those dirs and `.pytest_tmp_cache/` exist.
- New `.py` files **must** start with `from __future__ import annotations`. The minimum is Python 3.10, so runtime `X | Y` unions and `match` are fine; don't use 3.11+ features (`ExceptionGroup`, `typing.Self`, `tomllib`) without a fallback. Guard every optional-backend import with `try/except Exception`.

## Architecture

The codebase is organized around one hard rule: **pure (GUI-free) logic is separated from DearPyGui rendering** so the logic can be unit-tested without a DPG context. Anything importing `dearpygui` and needing a live context is an integration test; everything else is a normal unit test.

### Dialog composition (`_dialog.py` + `dialog/`)

`FileDialog` (in `_dialog.py`) is a thin orchestrator (`KeyboardMixin` subclass) that wires together three collaborators and exposes the public API (`show`/`hide`/`destroy`/`change_callback`):

- **`dialog/_state.py` — `DialogState`**: a plain dataclass holding *all* mutable state (nav history, selection, search, size cache, generation counters). No behavior beyond `navigate()`.
- **`dialog/_logic.py` — `DialogLogic`**: GUI-free business logic (navigation, listing, debounced search, background index build, dir-size computation). It never touches DPG directly — it calls back into the UI through injected callbacks (`refresh_ui_cb`, `show_error_cb`, `update_path_input_cb`, `update_size_cell_cb`).
- **`dialog/_ui.py` — `DialogUIBuilder`**: builds the DPG widget tree.

`FileDialog` also defines a set of `@property` **compatibility adapters** (`_current_dir`, `_selected_files`, `_row_entries`, …) that forward to `self.state`. These exist so `KeyboardMixin` (which predates the state split) keeps working. If you add navigation/selection state, put it on `DialogState` and add an adapter if `KeyboardMixin` needs it.

### Virtual filesystem (`vfs/` + `_filesystem.py`)

`DirectoryLister` (in `_filesystem.py`) is a **static facade**. It does not scan the disk itself — it asks `VFSRegistry.get_provider(path)` for a provider and delegates. Two providers exist:

- `LocalVFSProvider` — physical paths.
- `ArchiveVFSProvider` — virtual paths *inside* zip/7z archives.

**Archive virtual-path convention:** `C:\path\to\file.zip|/inner/dir` — a `|` separates the physical archive from the path inside it. This string format is threaded through navigation (`DialogLogic.navigate_to`/`go_up`), listing, and extraction. When you see `"|" in path` checks, that's archive handling.

`DirectoryIndex` (also in `_filesystem.py`) is the background recursive search index used for "search subfolders".

### Preview subsystem

Routing and rendering are split:

- **`_preview_registry.py`** — GUI-free routing. Extension `frozenset`s, the `PreviewKind` enum, `PreviewCapabilities`, and `resolve_preview_kind()`. **The order of checks in `resolve_preview_kind()` is load-bearing** (e.g. HTML and code are matched before generic text). Change it carefully; it has dedicated tests.
- **`_preview.py` — `PreviewPanel`**: owns the panel, maps `PreviewKind → BaseRenderer`, and drives the active renderer. It loads previews **in the background** (see "Background previews" below).
- **`renderers/`** — the DPG-facing renderer objects (`ImageRenderer`, `TextRenderer`, `DataRenderer`, `ArchiveRenderer`, `DocumentRenderer`, `FontRenderer`), each conforming to the `BaseRenderer` protocol in `renderers/_base.py` and receiving a `PreviewContext`. `ImageRenderer` draws on a `drawlist` (fit-to-pane, wheel zooms toward the cursor, left-button pan). Its worker shrinks Pillow decodes to `IMAGE_PREVIEW_TEXTURE_MAX_DIMENSION` (2048 px, `_preview_limits.py`) via `load_preview_raster()`, which returns a `PreviewRaster` with both source and texture size; layout, zoom and `ctx.image_cache` use the source size. The STB fallback (no Pillow/NumPy) is not capped. `DocumentRenderer` covers HTML/Markdown/PDF/Word/PPTX by delegating to the heavy renderers and pure loaders.
- **`_availability.py`** — every optional backend is probed once at import via `try/except` and exposed as a `*_available()` predicate. `chrome_available()` (in `_html.py`) checks `DPG_CHROME_BIN` / `CHROME_BIN` / `CHROME_PATH`, then bounded platform-specific Chrome locations without invoking html2image's unbounded search. Failed imports are `None` typed as `OptionalModule` (`_optional.py`), not `cast(Any, None)`.
- **HTML policy (`_html.py`)** — raw HTML is safe by default: parser allow-list + controlled CSP wrapper, no scripts or local/network resources. `DialogConfig.trusted_html_preview=True` is an explicit opt-in for raw `.html`/`.htm` only; Markdown and mammoth output always use the safe string entry point. Every Chrome render owns a separate temporary profile/output directory.
- **`_preview_*.py`** (`_preview_word`, `_preview_presentation`, `_preview_archive`, `_preview_spreadsheet`, `_preview_sqlite`, `_preview_table`, `_preview_font`) — **pure data loaders**: they parse a file and return plain Python data structures, no DPG. The `renderers/` objects consume them. This is why they're unit-testable.

**Background previews.** A renderer that implements `BackgroundRenderer.prepare(entry, ctx)` splits its work in two (types in `renderers/_base.py`):

- `prepare()` runs on the DPG thread and may read widget sizes. It returns a `PreviewJob`.
- The `PreviewJob` runs on a `JobManager` worker. It reads and parses the file (Pillow decode, mammoth, Markdown, HTML sanitizing via `prepare_html_file`/`prepare_html_string` → `PreparedHTML`, table/archive loaders) and **never calls DearPyGui**. It returns a `PreviewFinish`.
- The `PreviewFinish` runs on the DPG thread, under `dpg.mutex()`, and only builds widgets and textures (`HTMLRenderer.open_prepared`, `add_static_texture`, the STB `dpg.load_image` fallback).

`render()` stays as the synchronous path: `run_preview_job(self.prepare(...))`. `PreviewPanel` keeps a single-flight, latest-wins queue (`_load_generation`, `_load_lock`): one worker drains it and skips stale requests. The previous preview stays until the new one commits. A "Loading <name>..." line appears after `LOADING_PLACEHOLDER_DELAY`. Follow-up loads inside a preview (sheet/table switch, archive member) go through `ctx.run_in_background(label, job)` and keep the active renderer. `FileDialog` wires the panel with `set_notifier(self._schedule_ui_poll)`; its frame pump calls `apply_pending()`. Without a notifier (unit tests), every load runs synchronously. PDF is still synchronous: it keeps its own prefetch thread.

### Concurrency (`_job_manager.py`)

`JobManager` is a static class. `submit()` queues work on a **bounded pool of 8 daemon workers** so a burst of index/size/preview jobs cannot spawn one OS thread per task. `schedule_timer()`/`cancel_timer()` share **one** min-heap timer thread; due timers dispatch into the same pool. Timer deadlines are `time.monotonic()` values, never wall-clock; the same holds for every in-process TTL (index age, size cache, double-click window). `time.time()` is not used in the package. `shutdown()` cancels queued jobs, then joins.

**DPG is single-threaded.** Two invariants follow:

1. Background workers must not call DearPyGui at all. Listing, size, sidebar, preview-load, HTML render, and HTML resize results are stored as plain Python state. HTML results are applied by a `set_frame_callback` poll while holding `dpg.mutex()` because DPG dispatches frame callbacks on its callback thread; DearPyGui 2.2 fixes the older mutex/GIL inversion and is the minimum supported version. A worker taking `dpg.mutex()` directly is still forbidden.
2. Stale-result cancellation uses **generation counters** on `DialogState` (`bg_generation`, `index_generation`). A background task captures the counter value when it starts and bails if it no longer matches — navigating away or refreshing bumps the counter.

**Search results are published under one lock.** `DialogLogic._entries_lock` (re-entrant) makes "check that the result is still current, store `_local_entries`, notify the UI" a single step, and the generation bumps take the same lock, so a navigation cannot slip in between. A generation alone does not order two queries typed in the same folder, so every typed query also gets a ticket (`_search_seq`) and only the latest ticket may publish. The lock is never held while listing a directory or searching the index. Lock order is `_entries_lock`, then `FileDialog._ui_lock` — never the reverse.

**Frame polls are armed with `arm_frame_callback()`** (`_frame_callback.py`), never with a bare `dpg.set_frame_callback(dpg.get_frame_count() + 1, ...)`. Two reasons. DearPyGui keeps **one callback per frame number**, so two polls registering the same frame replace each other and the loser, which only re-arms from its own callback, is dead; the helper queues every request behind one shared registration. And a callback registered for a frame that has already started never fires; the helper re-reads the frame count after registering and retries further ahead. The helper's `_lock` is a **leaf lock**: no DearPyGui call happens while it is held. Every DPG call takes DPG's mutex, and polls arm callbacks while holding `dpg.mutex()`, so calling DPG under `_lock` deadlocks. The host application's own `set_frame_callback` can still take a frame from the shared one, and then no poll runs to re-arm itself. So the pumps never trust their "armed" flags (`FileDialog._sidebar_poll_armed`, `HTMLRenderer._poll_armed`): `FileDialog._ensure_ui_pump()` and `HTMLRenderer.ensure_poll()` always call the helper, which registers again once its frame has passed. Each dialog window carries an `item_visible_handler` heartbeat (`FileDialog._bind_pump_heartbeat`, item handler registry `_pump_handler`) that calls both on every frame the window is drawn; it needs no frame number, so a lost frame recovers within a frame or two.

**The explorer table is built in slices.** `DialogUIBuilder._render_entries_list()` builds only the first `FIRST_ROWS` rows; the rest wait in `DialogState.row_backlog` and the frame poll adds them `ROW_BUDGET` seconds at a time (`FileDialog._apply_pending_rows`). Code that needs every row in the table (sorting, select-all, keyboard moves past the built rows) calls `FileDialog._finish_pending_rows()` first. Directory-size jobs start when the last row exists.

### Shared-resource lifecycle

Themes, Chrome process tracking, the extraction temp dir, and `JobManager` are process-wide, reference-counted by `FileDialog._instance_count`. They are only torn down when the **last** `FileDialog` is destroyed. Individual HTML renders have isolated temporary Chrome sessions that clean themselves up. When touching shared cleanup code, preserve the last-dialog rule.

### Supporting modules

`_platform.py` (drives, special dirs, hidden-file rules, modifier keys — cross-platform), `_icons.py` (`IconRegistry`, loads the bundled `images/` icon set), `_styles.py` (`STYLE_REGISTRY`: labeled vs compact sidebar), `_keyboard.py` (`KeyboardMixin`; DPG keyboard handlers are global so they're guarded by a dialog-active check), `_types.py` (`DialogConfig`, `DialogMode`, `StyleVariant`, frozen `FileEntry`).

## DearPyGui gotchas (recurring in this codebase)

- The default DPG font has incomplete Unicode coverage — use ASCII (`v`, `>`, `<`) for built-in labels, or bind a Unicode-capable font when displaying international filenames. The demo uses `load_font_with_unicode()`.
- Never create or delete DearPyGui fonts per preview. On DPG 2.3 (ImGui 1.92) removing fonts from the atlas segfaults a later frame in about half of the font-to-font switches. No frame delay fixed it, and keeping every font until the dialog closed only moved the crash to the close. The font preview draws its sample with Pillow (`_preview_font.render_font_sample`) into a static texture in the panel's texture registry. `load_font_with_unicode()` is only for the host's UI font, loaded once at start-up.
- Use `with dpg.table() as id:` (context manager); `dpg.add_table()` returns an int, not a CM.
- The explorer table uses `clipper=True`, which places rows by multiplying the height of the first row. Every row must be equally tall: a non-file row goes through `DialogUIBuilder._add_plain_row()` (selectable inside a horizontal group, like the Name cell). A shorter row makes the end of a long listing unreachable.
- Store `add_raw_texture()`'s **integer** return value and pass it around; string tags for raw textures are unreliable across delete/recreate cycles.
- `self.state.current_dir` is used everywhere instead of `os.chdir()` — never mutate the process CWD.
