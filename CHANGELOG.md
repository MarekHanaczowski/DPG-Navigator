# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [1.0.0rc2] - 2026-12-21

Second release candidate for 1.0.0. It fixes the findings of an audit of
rc1: archive extraction, the safe HTML preview, the UI pump after a lost
frame, the callback contract, preview resource limits, a crash in the font
preview and textures left behind by previews. Some of the fixes are
breaking; they are marked below. Until 1.0.0, only fixes for bugs found in
this release candidate go in.

### Changed

- `FileDialog.show()` after `destroy()` raises
  `RuntimeError("FileDialog has been destroyed")` instead of DearPyGui's
  "Item not found" error; `hide()` after `destroy()` does nothing.
- Use as a context manager (`with FileDialog(...) as fd:`, which calls
  `destroy()` on exit) is part of the documented public API. The README
  states that `destroy()` must run before `dpg.destroy_context()`.
- **Breaking:** Every `bool` field of `DialogConfig` must be a `bool`; any
  other value raises `TypeError`. Before, `trusted_html_preview="false"` was
  truthy and turned trusted HTML previews on (likewise `modal="no"` or
  `allow_drag="False"`).
- **Breaking:** `FileDialog(...)` raises `TypeError` instead of dropping an
  argument: when `config` is combined with keyword options
  (`FileDialog(config=cfg, modal=False)` ignored `modal`), when the arguments
  are swapped (`FileDialog(on_select, cfg)` ignored `cfg`), and when the
  callback is neither `None` nor callable (`FileDialog("x")` failed only when
  Open was pressed). `change_callback()` rejects a non-callable.
- **Breaking:** The callback contract is enforced and documented in the
  README ("Callback contract"): the callback gets a non-empty `list[str]` of
  existing paths that fit the mode.
  - In `OPEN_FILES`, Ctrl+click and Ctrl+A no longer select folders. A typed
    name or absolute path must be an existing file: a folder is opened
    instead, and a missing file shows "File not found" and keeps the dialog
    open. Open with nothing selected or typed does nothing instead of calling
    `callback([])`.
  - In `OPEN_DIRS`, Open with nothing selected returns the current folder
    instead of `[]`, and a typed name must be an existing folder.
- `SelectionCallback` takes its argument positional-only, so a callback such
  as `def on_select(selected_files: list[str]) -> None` (the README example)
  type-checks; mypy rejected it before. The `FileDialog` overloads also
  reject `FileDialog(config=cfg, modal=False)` and `FileDialog(on_select, cfg)`.
- The font preview draws its sample text with Pillow (FreeType) into a
  texture and loads in the background like the other previews. It no longer
  loads the previewed file into DearPyGui as four fonts. Without Pillow the
  panel says to install `dpg-navigator[preview]`.
- Raised the minimum `openpyxl` to 3.0.6. Older releases use `numpy.float`,
  which numpy 1.24 (the declared minimum) removed, so with numpy installed
  `import openpyxl` failed and Excel previews were silently unavailable.

### Fixed

- Leaving a font preview no longer crashes the application on DearPyGui
  2.3. Deleting the preview's fonts from the font atlas crashed a later frame
  in about half of the switches from one font preview to another, and
  delaying the deletion by up to 10 frames only made it rarer. The preview
  now creates no DearPyGui font (see Changed).
- HTML, Markdown and Word previews no longer leave a texture registry behind
  on every render and every pane resize. Their textures now go into the
  preview panel's registry, which is deleted with the dialog.
- Members of one archive no longer overwrite each other when extracted. All
  members shared one directory tree, so names that differ only in case
  (`xt_TCPMSS.c` and `xt_tcpmss.c`) were the same file on Windows and macOS,
  and selecting both returned two paths with the same content. Each member is
  now extracted into its own folder; the returned path still ends with the
  member's file name.
- Opening a member of a solid 7z archive no longer decompresses an unbounded
  amount of data. Reaching a member decodes every member stored before it in
  the same solid block, so a 153 KB archive with 1 GiB of zeros before a
  5-byte file took 5.2 s. A member with more than 512 MiB stored before it is
  now refused.
- HTML, Markdown and Word previews in a narrow preview pane no longer lose
  the right-hand part of the text. Chrome lays a page out at least 500 px
  wide, so a narrower pane now gets a 500 px render scaled down to fit. The
  20 px Windows overscan crop, which cut real content, is gone.
- The dialog no longer freezes when the host application registers its own
  `dpg.set_frame_callback` for the frame the dialog's update pump had armed
  (for example `dpg.set_frame_callback(1, on_startup)` after creating the
  dialog). DearPyGui keeps one callback per frame, so the pump stopped, and
  listings, search results, row slices, folder sizes and background previews
  were never applied after the first navigation. The pump no longer trusts
  its "armed" flag, and the dialog window re-arms it on every frame it is
  visible (`item_visible_handler`). The HTML preview poll recovers the same
  way.
- A worker left running by a timed-out `JobManager` shutdown (a slow job
  while the last dialog closes) no longer swallows the stop signals of the
  next worker pool. Before, each later `destroy()` blocked for 2 s and left
  one more worker thread alive per create/destroy cycle.
- The file-name field kept a file's name after navigation: clicking `a.txt`,
  opening `sub` and pressing Open returned the non-existent `sub/a.txt`, also
  after reopening the dialog. The field is now emptied on every navigation,
  on `show()`, after a successful return, and when a folder is clicked in
  `OPEN_FILES`.
- `OPEN_DIRS` inside an archive reported "Could not extract … encrypted,
  corrupted …"; it now says that folders inside an archive cannot be selected.
- A selected file deleted after the folder was listed was passed to the
  callback; Open now reports it and keeps the dialog open.
- Ctrl+click with `multi_selection=False` highlighted a row without selecting
  it; it now acts as a plain click.
- The selection and the file-name field are reset before the callback runs,
  so a callback that raises or reopens the dialog no longer sees the old
  selection.
- PowerPoint preview decodes each distinct picture once and stays within a
  per-presentation budget of 64 pictures and 16 million pixels. Before, a
  deck that reused one large picture on many slides decoded it for every
  slide, with no overall limit. Pictures beyond the budget show an
  "[image omitted: preview limit]" line, and a picture used on many slides
  gets a single texture.
- Image, font, PDF and PowerPoint previews no longer leak DearPyGui textures
  and registries. Each preview panel keeps one texture and one font registry,
  deleted in `FileDialog.destroy()`; the image texture is freed when the
  preview is cleared; the shared icons live in one registry freed with the
  last dialog.
- SQLite preview no longer creates `-wal`/`-shm` files next to a database
  without a live WAL (`immutable=1`), keeps generated columns aligned with
  their headers, truncates large text and BLOB cells inside SQLite instead of
  loading them whole, and opens UNC paths and names containing `#`, `%` or
  spaces.
- A failed `.xlsx` preview no longer keeps the file open (locked on Windows).

### Security

- Selecting or previewing a ZIP member named with a UNC path
  (`//host/share/x`) no longer makes Windows connect to that host. The path
  check ran on the stored name, so it opened `\\host\share\x`, and Windows
  sent the user's NTLM credentials, before the member was refused. Members
  whose stored name is absolute or has a drive or UNC prefix (`/x`, `C:x`,
  `C:/x`, `//host/share/x`) are now refused before any path is built, in ZIP
  and 7z archives, and are no longer listed.
- Safe-mode HTML previews now apply their Content-Security-Policy.
  html2image wrapped every page in its own `<html><head><body>` template,
  which moved the CSP `<meta>` into `<body>`, where Chrome ignores it, and
  rendered the page in quirks mode. The page is now written to the render's
  temporary folder exactly as prepared (UTF-8 with a byte order mark), and
  Chrome loads that file.
- The safe-mode HTML sanitizer no longer stalls on hostile markup. Deep
  nesting, re-opened formatting tags, finely split text or content misplaced
  in tables could keep the preview worker busy for minutes on a few hundred
  KiB. Parsing now stops at fixed limits (20,000 tags, 100,000 character
  references, 20,000 elements, 256 levels of nesting, plus text-copy and
  table-placement budgets), and the preview shows "too complex for preview".
  Sanitized output is unchanged.

## [1.0.0rc1] - 2026-11-23

First release candidate for 1.0.0. The public API is frozen and defined in the
README ("Public API and Versioning"); breaking changes are marked below. Until
1.0.0, only fixes for bugs found in this release candidate go in.

### Added

- `FileDialog.tag`: the read-only DearPyGui tag of the dialog window. When the
  configured tag is already in use, it includes the `_xxxxxxxx` suffix added at
  construction.
- Drag and drop delivers the file: a dragged row's payload carries its path as
  `drag_data` (a `list[str]`), and the new `FileDialog.drag_payload_type`
  property gives the payload type for a drop target. Before, the payload had
  no data, so a drop target could not tell which file was dragged. Files
  inside an archive are no longer draggable.
- `load_font_with_unicode` is exported from `dpg_navigator`. It was documented
  in the README but only importable from the internal `renderers.font` module.
- README documents every `DialogConfig` field, the HTML preview policy and the
  known limitations. The release checklist covers release candidates.

### Changed

- **Breaking:** `DialogConfig` fields are keyword-only. Write
  `DialogConfig(title="Open")`; `DialogConfig("Open")` now raises `TypeError`.
- Raised minimum versions of optional dependencies. The old minimums did not
  work, as found by installing every dependency at its declared floor:
  - `Pillow>=9.3`: older wheels crash DearPyGui 2.2 on Windows when PIL is
    imported before `setup_dearpygui()`.
  - `python-docx>=0.8.11`: older releases import `collections.Sequence` and fail
    on Python 3.10+.
  - `html2image>=2.0.4`: the first release with `html2image.browsers.chromium`.
    On older ones the hook that tracks and cancels Chrome processes was
    silently not installed.
  - `py7zr>=1.0`: the first release with the `py7zr.io` streaming writer. On
    older ones the extract size limit was checked only after the whole member
    was written to disk.

### Removed

- **Breaking:** `FileEntry` is no longer exported from `dpg_navigator`. No
  public API returned or accepted it; the selection callback receives a list of
  path strings.
- **Breaking:** `pygments_available()` and the `[code]` extra. Pygments was
  never used for rendering: source files still preview as monospace text
  without it. Remove `[code]` from your requirements.

### Fixed

- A sheet, table or archive-member click in the old preview no longer cancels the
  load of a newly selected file; the follow-up is ignored while the new file loads.
- A failed sheet switch no longer leaves "Loading ..." on screen.
- Failed loads (unreadable text, CSV, XML or Markdown; damaged Excel, Word,
  PowerPoint or archive files) show "Preview failed" with the reason instead of
  an empty pane.
- A preview worker that is cancelled, crashes or cannot start fails the waiting
  load with an error instead of leaving it pending.
- Without NumPy, an STB-format image whose header cannot be probed is decoded
  with Pillow (shrunk first) instead of an unchecked full-size STB load.

## [1.0.0b9] - 2026-11-23

### Changed

- **Previews load in the background.** Selecting a large image, a Word
  document, a presentation with pictures, Markdown, HTML, a spreadsheet, a
  SQLite database or an archive no longer freezes the dialog while the file
  is read and parsed. The file is decoded on a worker; only the widgets are
  created on the DearPyGui thread. Before, a 12 MP photo held the dialog for
  about 1 s and a PowerPoint deck with images for about 2.5 s.
- While a preview loads, the previous one stays on screen. If loading takes
  longer than 0.1 s, the panel shows "Loading <name>...". When files are
  selected quickly one after another, only the last one is loaded.
- Switching the Excel sheet or SQLite table, and opening a file inside an
  archive, also load in the background.
- PowerPoint pictures are decoded at the width they are shown at, instead
  of at full size, which uses less memory.
- **Large photos no longer stall the dialog when the preview appears.**
  The image preview texture is capped at 2048 px on the long edge; the
  picture is shrunk on the worker before it is converted for upload. Showing
  a 12 MP photo now holds the DearPyGui thread for about 55 ms instead of
  0.23-0.33 s, and a 24 MP photo for about 50 ms instead of 0.45-0.63 s. Fit,
  zoom and pan still use the original size, so the picture is laid out
  exactly as before; past roughly 3x zoom it is magnified from the smaller
  texture. Without Pillow or NumPy, images still load through DearPyGui's
  STB loader at full size, because that path cannot shrink them cheaply.
- Palette (GIF, 8-bit PNG) and 1-bit images are converted to RGBA before
  they are shrunk, so a shrunk preview is smoothed instead of aliased.
- Dev tooling: mypy is pinned to `2.4.*` (was `2.3.*`). The package type
  checks clean under 2.4 without code changes.

### Fixed

- The textures of PowerPoint pictures were not freed when the preview was
  cleared.
- Arming a frame poll could deadlock the application. The shared frame
  pump held its own lock while calling DearPyGui, which waits for
  DearPyGui's mutex. A poll that already held that mutex and armed another
  poll at the same time (for example, an HTML preview being applied while
  the application resized it or called `show()`) waited for the same lock.
  The pump no longer calls DearPyGui while holding its lock.

## [1.0.0b8] - 2026-11-22

### Removed

- **Python 3.9 support.** The minimum is now Python 3.10 (`requires-python
  = ">=3.10"`). Python 3.9 reached end of life in October 2025. On 3.9, pip
  keeps installing 1.0.0b7, the last release that supports it.

### Fixed

- A search finishing in the background while the user navigates can no
  longer replace the new folder's internal listing with the old one. The
  generation check and the write now happen under one lock, which the
  generation bumps also take.
- A slow search for an earlier query can no longer overwrite the results of
  a later one: every typed query gets a ticket, and only the latest ticket
  may publish. A subfolder index that finishes during the search debounce no
  longer shows the new query's subfolder hits under the previous listing.
- The search and HTML-resize debounce timers are timed with the monotonic
  clock, so a system clock adjustment (an NTP step or a manual change) can
  no longer delay them or fire them early. The same goes for the age of
  the subfolder index, the folder-size cache and double-click detection.
- The dialog could stop refreshing for good. Its frame poll re-armed itself
  for "the next frame" from DearPyGui's callback thread; when that frame had
  already started, the callback never fired and no listing, sidebar or size
  update was applied again. The same applied to the HTML preview poll. A
  registration is now checked against the frame count and repeated for a
  later frame when it came too late.
- Markdown, HTML and Word previews could stay on "Rendering..." forever, or
  the file list could stop updating after such a preview. The preview poll
  and the dialog's own poll each registered a callback for the next frame,
  and DearPyGui keeps only one callback per frame, so one of them was never
  called again. Both now share a single frame callback.

### Changed

- Opening a large folder no longer freezes the dialog while the table is
  built. The first 200 rows appear with the listing and the rest are added
  a few milliseconds per frame, so the window keeps drawing and reacting; a
  folder of 5000 files used to block it for about half a second. The whole
  listing takes longer to complete (about one second for 5000 files at
  60 Hz). Sorting, Ctrl+A and keyboard moves past the rows built so far
  finish the listing first.
- The file table draws only the rows in view. With 5000 rows a frame costs
  0.3 ms instead of 16 ms. The ".." row and the subfolder separator are now
  as tall as file rows, which that requires.
- Listing a folder, building the subfolder index and computing folder sizes
  read each entry's size, time and hidden flag from the directory scan
  instead of making two more system calls per entry. On Windows a 5000-file
  folder lists in about 35 ms instead of 690 ms. The listed size and time
  are now the directory's own copy, as in Explorer, so a file that is still
  being written can lag until it is closed.
- Dev tooling: mypy is pinned to `2.3.*` on every supported Python (the
  separate `1.19.*` pin for 3.9 is gone) and runs on every CI job; ruff
  targets `py310`.

## [1.0.0b7] - 2026-10-31

### Fixed

- 7z extraction works again: the budget writer subclasses `py7zr.io.Py7zIO`
  (write/read/seek/flush/size/close). An incompatible py7zr (`TypeError` or
  `AttributeError`) falls back to a plain extract, and every failure removes
  the partial file. py7zr releases without `py7zr.io` (0.20) use the fallback.
- Path containment checks use `os.path.commonpath`, so folders and typed
  names at a drive or filesystem root are accepted, and paths on another
  drive are rejected. A rejected typed file name now shows a message and
  keeps the dialog open instead of returning an empty selection.
- "Search subfolders" replays a query typed while the index was building.
- Directory sizes count depth with `os.path.relpath`; a scan cut off at the
  depth cap shows a lower bound such as `>= 3 KB`.
- SQLite preview cuts cells at 500 characters, shows BLOBs as
  `<BLOB n bytes>`, and runs `PRAGMA trusted_schema=OFF`.
- Folder and file names: only an exact `..` is traversal (`v1..2` is valid).
  On Windows, reserved device names, `<>:"|?*`, control characters, and a
  trailing dot or space are rejected with a specific message.
- Solid 7z archives show `-` for Packed and Ratio instead of `0 B`/`100%`.
- Linux special folders read `user-dirs.dirs` and ignore entries that point
  at `$HOME`; macOS honors the `UF_HIDDEN` flag.
- Archive virtual paths split on the first `|` whose left side ends with a
  zip/7z extension, in the VFS, the dialog logic, and
  `is_archive_virtual_path`.
- Failed `JobManager` jobs are logged with a traceback.

### Changed

- CI tests Python 3.14 on Ubuntu; ruff and mypy are pinned to `0.17.*` and
  `2.3.*` (`1.19.*` on Python 3.9).
- The sdist uses root-anchored include patterns and leaves out `docs/audits/`.

## [1.0.0b6] - 2026-08-29

### Added

- Shared preview limits module gates image pixels, decompressed OOXML,
  font magic/size, archive write budgets, and safe-mode `data:image` size.
- HTML preview limits (`DPG_HTML_RENDER_H`, `DPG_HTML_MAX_RENDER_W`,
  `DPG_HTML_MAX_BYTES`, `DPG_CHROME_TIMEOUT`, `DPG_HTML_RESIZE_DEBOUNCE`)
  can be overridden from the environment.

### Fixed

- Directory sizes fill in after deferred listing; subfolder index restarts
  after filter/refresh. Shared UI poll isolates per-dialog errors and no
  longer calls DearPyGui from workers.
- `destroy()` always decrements the instance counter. Ctrl+A is ignored
  while typing in search/path/filename. Mammoth Word and STB image paths
  honor the same preview limits as the loaders.
- Archive extract streams with a byte budget; listings honor `show_hidden`;
  relative sibling archives resolve against the host directory.
- HTML Chrome sessions retry locked-profile cleanup, skip reused PIDs,
  keep the first screenshot if a wider second capture fails, and unpatch
  html2image on last-dialog shutdown (kept installed while a render
  worker is still in flight).
- Listings queued by background search carry the generation they were
  built under, so a stale search result can no longer overwrite a fresh
  navigation listing. `JobManager.submit()` is atomic against
  `shutdown()`, and shared-theme teardown can't make `destroy()` raise.
- ZIP members stored with backslash separators list as nested paths and
  extract via their normalized names; members with `..` segments are
  refused up front. A stream failure mid-extract unlinks the partial
  write, and the 7z fallback relocates raw-named payloads before the
  budget check. `allow_large_extensions` raises a small cap to the
  bounded large-preview budget instead of being a silent no-op.
- Image preview draws onto a drawlist so the first view fits the pane
  without cropping. Mouse wheel zooms toward the cursor; left-button
  drag pans.

### Changed

- Minimum Python is now 3.9. Publish verifies the git tag against
  `__version__` and pins `build`/`twine`. Twine 7.0 and
  `gh-action-pypi-publish` 1.14.2 accept hatchling Metadata-Version 2.5.

## [1.0.0b5] - 2026-08-29

### Added

- `DialogConfig.trusted_html_preview` provides an explicit opt-in for raw
  `.html`/`.htm` fidelity. Markdown and Word previews always remain in safe mode.
- HTML preview status reports when content reaches the 8000 px vertical render
  ceiling.

### Fixed

- `FileDialog` increments the class instance counter so closing the first of
  two dialogs no longer shuts down `JobManager`, Chrome, or the extract temp dir.
- Directory listing and search refresh queue onto the DearPyGui thread instead
  of rebuilding the explorer table from a worker under `dpg.mutex()`.
- Global keyboard handlers require the dialog window or a child to have focus.
  Ctrl+A is a no-op when `multi_selection` is off. Explorer `row_entries` is
  cleared on each rebuild.
- `|` is treated as an archive virtual path only when the left side has a
  zip/7z extension, so a POSIX filename containing `|` is not routed as VFS.
- `DirectoryIndex.build` does not publish when the generation changed after
  the walk. Deep search ignores an index whose root is not the current directory.
- Archive extract rejects symlink members and compares the written size to
  `max_size` (encrypted 7z uses `needs_password()`).
- Image preview thumbnails oversized pixel dimensions before `convert("RGBA")`.
- Word, Excel, and PowerPoint loaders reject files larger than 32 MB.
- Raw HTML, Markdown, and mammoth output use one structural sanitizer and a
  controlled CSP wrapper. Safe previews cannot execute script or load local or
  network resources; only validated embedded raster `data:image` sources remain.
- HTML render and resize workers no longer call DearPyGui. Immutable results are
  applied by a generation-guarded frame poll under the DPG mutex, including
  failures.
- Trusted overflow markers use a signed 10x10 area, and auto-trim preserves dark
  or sparse content rows.

### Changed

- DearPyGui 2.2 is now the minimum supported version.
- Every HTML render uses a fresh temporary Chrome output, temp, profile, and
  crash-dump directory; the directory is removed after success, failure, or
  cancellation. Safe and trusted mode receive separate Chrome flag sets.
- Safe mode no longer relies on Chromium's obsolete `--disable-javascript`
  switch; parser sanitization and CSP are the authoritative controls.
- Session extract directory is created with `tempfile.mkdtemp`.
- `.eps` is no longer routed as a Pillow image preview (Ghostscript).
- Chrome `<-loopback>` docs: the token forces loopback HTTP through the dead
  proxy; `file://` is not an HTTP proxy hop.
- Module and class docstrings, README, CLAUDE.md, and the release checklist
  match post-1.0.0b4 behavior: VFS facade, bounded `JobManager`, Chrome
  `DPG_CHROME_BIN` / `chrome-headless-shell`, sidebar drive updates on the
  DPG thread, and xvfb as a required CI job.

## [1.0.0b4] - 2026-08-18

### Added

- Font preview loads Unicode-aware fonts with Polish diacritics and common
  punctuation (€, dashes, quotes); explicit glyph-range registration is used only
  on DearPyGui versions that require it, with pangrams including „Zazółć gęślą jaźń”.
- CI generates a CycloneDX SBOM (`sbom.cdx.json`, artifact `sbom-cyclonedx`).
- PDF preview supports mouse-wheel page navigation and updates the page counter.
- Preview routing now includes the live `.ttf`/`.otf` font renderer.
- Public `SelectionCallback` protocol types the host OK handler as
  `list[str] → None`. `FileDialog` constructor overloads distinguish
  `DialogConfig` from keyword options. `DialogConfig` validates sizes, filters,
  paths, and `custom_dirs` at construction.
- `THIRD_PARTY_NOTICES.md` lists bundled Icons8 assets and SPDX licenses for
  packages declared in `pyproject.toml`. The file ships in the sdist and is
  force-included in the wheel.
- `.pre-commit-config.yaml` runs ruff, `ruff format`, and mypy from the
  active `[dev]` environment. `pre-commit` is a `[dev]` extra on Python >= 3.9.
- CI enforces 75% coverage on GUI-free preview loaders, VFS, and dialog logic
  (Ubuntu 3.13 job only).

### Changed

- GitHub Actions third-party steps are pinned to commit SHAs (not floating tags)
  in `ci.yml` and `publish.yml`.
- Tests cover ZipSlip extraction (ZIP/7z), DialogLogic archive navigation
  (`navigate_to`, `go_up`, `go_back`), Word HTML vs text preview switching, and
  FileDialog refusal of oversize archive members on OK/Enter.
- Source-code preview is documented as monospace text; the `[code]` extra no
  longer claims Pygments/Chrome highlighting or pulls html2image.
- HTML preview docs match Chrome flags: JavaScript is disabled and network
  access is blocked; the overflow marker does not run while JS is off.
- CI jobs run with `permissions: contents: read`. Dependabot watches GitHub
  Actions and pip dependencies weekly.
- Background work runs on a bounded daemon thread pool (8 workers) instead of
  one OS thread per task. Shutdown cancels queued jobs so they never start, and
  logs a warning if workers are still running after the join timeout.
- HTML and PDF preview cancel the previous render/prefetch `Future` on close and
  when a new job is submitted, so a queued Chrome/pypdfium2 task is skipped.
- HTML preview owns in-flight Chrome child processes: `close()` kills that
  preview's browser tree, and last `FileDialog.destroy()` kills any leftover
  before deleting the session profile. The 30s subprocess timeout remains a
  backstop.
- CI runs the opt-in DearPyGui smoke tests under xvfb as a required PR gate,
  installing Chrome and `chrome-headless-shell`, and setting
  `DPG_CHROME_NO_SANDBOX=1` so HTML/Word-HTML screenshots can start. Cases still
  skip when no browser is resolvable. The xvfb job points html2image at
  `chrome-headless-shell` via `DPG_CHROME_BIN`.
- `requirements.txt` no longer duplicates dependency pins; it installs this
  project from `pyproject.toml`.
- Ruff lint covers pyflakes, whitespace, isort, bugbear, pyupgrade, and
  simplify (`target-version` py38). CI also runs `ruff format --check`.
- mypy type-checks the whole `dpg_navigator` package (tests excluded) from
  `[tool.mypy] files` with `disallow_untyped_defs`, `warn_return_any`, and
  `disallow_any_generics`. Optional backends use `OptionalModule` instead of
  `cast(Any, None)`.
- `ruff format --check` skips Markdown (`*.md`). Ruff 0.16+ otherwise rewrites
  Python fences in README and audit notes.

### Fixed

- HTML preview Chrome flags: the dead proxy is unquoted
  `--proxy-server=http://127.0.0.1:1` (quoted `127.0.0.1:0` can hang the
  screenshot on POSIX). `file://` HTML bypasses that proxy
  (`--proxy-bypass-list=<-loopback>`). CI/`DPG_CHROME_NO_SANDBOX` adds
  `--no-zygote` and skips `--disable-gpu`. The xvfb job runs
  `chrome-headless-shell` because full Chrome for Testing hangs on
  html2image's `--screenshot` CLI. Integration smokes wait past the 30s
  Chrome subprocess timeout.
- Sidebar drive lists are applied on the DearPyGui thread via a frame
  callback, not from a worker inside `dpg.mutex()`, so two dialogs no longer
  segfault under xvfb during `render_dearpygui_frame`.
- Text preview binary/UTF-16 detection now inspects real BOM and NUL bytes
  instead of escaped ASCII lookalikes, so UTF-16 files decode and binary files
  are no longer shown as cp1250 garbage.
- Background listing and directory-size updates marshal through `FileDialog`'s
  `_safe_*` helpers (destroyed check + `dpg.mutex()`), instead of calling DPG
  directly from worker threads.
- Confirming a selection inside an archive (Enter or OK, not only double-click)
  extracts the member before invoking the host callback.
- The Subfolders checkbox now updates `search_subfolders` and drops deep-search
  rows when unchecked.
- `html_available()` / `chrome_available()` are implemented once in `_html.py`
  (`html2image` + numpy + Pillow, cached Chrome binary). `_availability`
  delegates instead of probing html2image alone.
- Excel preview stops after the display bound instead of scanning the whole
  sheet, and reports `N+` when more rows remain.
- Alt+Up, Enter on the `..` row, and double-click on `..` call `DialogLogic.go_up()`,
  so archive virtual paths leave the archive instead of mangling the `|` path.
- PDF and STB/Pillow image previews refuse files above a size cap before decode.
- HTML preview strips `file:` URLs and keeps Chrome's user-data dir plus PNG
  output in a per-session temp folder removed on last `FileDialog.destroy()`.
- HTML screenshot PNGs are read from Chrome's session output directory, not the
  process temp root.

## [1.0.0b3] - 2026-07-10

### Fixed

- HTML preview now falls back to raw-text rendering when the HTML backend
  (html2image + Chrome) is unavailable, instead of leaving a stale preview.
- Extracted archive temp files are cleaned up only when the last dialog
  instance is destroyed, so closing one dialog no longer deletes preview
  files another dialog is still using.
- Recursive search index now honors `show_hidden` (hidden directories are
  descended only when enabled) and no longer follows symlinked directories,
  which could let the index escape the selected tree or loop on cycles.
- Search input reads (`get_value`/`does_item_exist`) in the debounced search
  worker now happen inside `dpg.mutex()`; only plain Python values cross the
  mutex boundary, closing a race with dialog teardown and navigation.
- Selecting a member inside an archive (double-click) now extracts with an
  anti-bomb size cap instead of extracting unbounded data to disk.
- Word `.docx` files are again rendered pixel-perfect through mammoth + Chrome
  when that backend is available (the router previously always used the
  python-docx text fallback), matching the documented behavior.
- The Chrome screenshot subprocess now runs with a timeout, so a hung browser
  is killed and the render fails cleanly instead of leaving the panel stuck on
  "Rendering..." forever.
- Removed a stray trailing-whitespace line in the text-preview pager.

### Added

- `chrome_available()` detects whether a Chrome/Chromium binary is resolvable
  (not just the Python packages). HTML preview now degrades to raw text when
  the browser binary is missing, instead of failing at render time.

### Changed

- Documented that HTML, Markdown, Word-HTML, and code previews require a
  Chrome/Chromium binary in addition to the Python `[html]` extra, with a
  security note about rendering untrusted HTML in headless Chrome.
- The publish workflow now runs the full CI quality gate (ruff, mypy, pytest)
  before building or publishing any distribution.
- CI now covers macOS and Python 3.11/3.12 (matching the declared support) and
  runs an informational `pip-audit` dependency scan.
- Lowered the minimum supported Python from 3.10 to **3.8**. All modules now use
  `from __future__ import annotations`, the `slots=True` dataclass option (3.10+)
  was dropped, and the non-cryptographic MD5 naming falls back gracefully where
  `usedforsecurity` is unavailable (3.8). Note: on 3.8/3.9 some optional preview
  backends resolve to older releases, since their latest versions require newer
  Python.

### Performance

- The recursive search index is capped at 50,000 entries; a huge tree keeps a
  usable partial index instead of growing unbounded in memory.
- Archive member listing uses a top-k selection instead of sorting the full
  member list, keeping the cost roughly linear for archives with many members.
- SQLite previews use a bounded row count (scanning at most 100,000 rows and
  reporting `N+`) instead of a full `COUNT(*)` on large tables.

## [1.0.0b2] - 2026-06-01

### Added

- Linux and Windows CI for Python 3.10 and 3.13 with ruff, mypy, and pytest.
- Pytest annotations for failures reported by GitHub Actions.
- Maintainer release checklist in `docs/releasing.md`.
- Pure preview data loaders and focused tests for ZIP/7z, CSV/TSV, Excel, and SQLite.
- Pure Word and PowerPoint content loaders with focused tests.
- Heavy-path benchmark runner and a Windows/Python 3.13 baseline.

### Changed

- Centralized archive member extraction in `DirectoryLister.extract_from_archive()`.
- Made dialog and preview resource cleanup idempotent.
- Extracted preview format routing into a dedicated registry.
- Expanded mypy coverage across pure filesystem, preview, platform, icon, style, and keyboard modules.

### Fixed

- Blocked oversized archive members before extraction while allowing configured preview-safe formats.
- Escaped SQLite table identifiers and bounded displayed rows and columns.
- Made filesystem and platform tests portable across CI runners.
- Released PowerPoint inline-image textures when previews change or the panel is destroyed.

## [1.0.0b1]

- Initial beta release.
