"""Font preview renderer and the public ``load_font_with_unicode`` helper.

The preview draws its sample with Pillow into a texture (``_preview_font``)
and never loads the previewed file into DearPyGui. ``load_font_with_unicode``
is for host applications that load their own UI font once, at start-up.
"""

from __future__ import annotations

from typing import Any

import dearpygui.dearpygui as dpg  # type: ignore[import-untyped]

from .._preview_font import FONT_SAMPLE_LINES, FontSample, font_sample_available, render_font_sample
from .._preview_limits import FONT_PREVIEW_MAX_BYTES, exceeds_bytes, font_magic_ok
from .._types import FileEntry
from ._base import BackgroundRenderer, PreviewContext, PreviewFinish, PreviewJob, error_finish, run_preview_job

_LATIN_EXTENDED_A = (0x0100, 0x017F)
_LATIN_1_SUPPLEMENT = (0x00A0, 0x00FF)

# Explicit Polish letters + punctuation (DPG 1.x needs these in the atlas).
_POLISH_AND_PUNCT_CHARS: tuple[int, ...] = (
    0x00F3,
    0x0105,
    0x0107,
    0x0119,
    0x0142,
    0x0144,
    0x015B,
    0x017A,
    0x017C,
    0x00D3,
    0x0104,
    0x0106,
    0x0118,
    0x0141,
    0x0143,
    0x015A,
    0x0179,
    0x017B,
    0x20AC,
    0x2013,
    0x2014,
    0x2018,
    0x2019,
    0x201C,
    0x201D,
    0x2026,
    0x2022,
)
# Back-compat alias for tests that imported _EXTRA_CHARS.
_EXTRA_CHARS = _POLISH_AND_PUNCT_CHARS


def _dpg_needs_manual_glyph_ranges() -> bool:
    """True when DPG still requires explicit glyph ranges (pre-2.3).

    DearPyGui 2.3+ builds the font atlas on demand; ``add_font_range*`` /
    ``add_font_chars`` are deprecated no-ops and emit DeprecationWarning.

    Uses the installed package version (not ``get_major_version()``), which
    can crash outside an active DPG context on some builds.
    """
    try:
        from importlib.metadata import version as pkg_version

        parts = pkg_version("dearpygui").split(".")
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
        return (major, minor) < (2, 3)
    except Exception:
        # Unknown install: prefer registering ranges (harmless if no-op).
        return True


def _register_unicode_ranges() -> None:
    """Bake glyph ranges into the font currently being defined (dpg.font context).

    Only runs on DPG < 2.3, where Basic Latin is the default atlas and Polish
    diacritics would otherwise render as mojibake/tofu. On 2.3+ this is a no-op
    (auto atlas) so we skip the deprecated APIs entirely.
    """
    if not _dpg_needs_manual_glyph_ranges():
        return
    dpg.add_font_range_hint(dpg.mvFontRangeHint_Default)
    dpg.add_font_range(_LATIN_1_SUPPLEMENT[0], _LATIN_1_SUPPLEMENT[1])
    dpg.add_font_range(_LATIN_EXTENDED_A[0], _LATIN_EXTENDED_A[1])
    dpg.add_font_chars(list(_POLISH_AND_PUNCT_CHARS))


def polish_sample_text() -> str:
    """Return the Polish pangram used in the preview (for tests)."""
    return FONT_SAMPLE_LINES[4]


def load_font_with_unicode(path: str, size: float | int) -> Any:
    """Load a font file into DearPyGui with Latin-1 and Latin Extended-A glyphs.

    Call it inside ``dpg.font_registry()`` and pass the result to
    ``dpg.bind_font()``. DearPyGui 2.3+ builds its glyph atlas on demand, so
    there the font is loaded as is; on 2.2 the Latin ranges and Polish
    characters are registered explicitly. Public API: exported from
    ``dpg_navigator``.
    """
    with dpg.font(path, size) as font_id:
        _register_unicode_ranges()
    return font_id


class FontRenderer(BackgroundRenderer):
    """Preview a .ttf/.otf as sample text drawn by Pillow into a texture.

    The file is never loaded into DearPyGui: creating and deleting DearPyGui
    fonts per preview crashed DearPyGui 2.3 (see ``_preview_font``). The
    worker checks the file and draws the sample; the finish step only
    uploads the texture, which goes into the panel's texture registry.
    """

    _SAMPLE_PADDING = 24
    """Pane width the sample leaves free (child window padding, scrollbar)."""

    _DEFAULT_SAMPLE_WIDTH = 600

    def __init__(self) -> None:
        self._texture: int | str | None = None

    def prepare(self, entry: FileEntry, ctx: PreviewContext) -> PreviewJob:
        """Read the pane width (DPG thread) and return the worker job."""
        width = self._sample_width(ctx)
        path = entry.full_path

        def job() -> PreviewFinish:
            if exceeds_bytes(path, FONT_PREVIEW_MAX_BYTES):
                return error_finish(ctx, "Font preview failed", "File too large for preview")
            if not font_magic_ok(path):
                return error_finish(ctx, "Font preview failed", "Unrecognized font format")
            if not font_sample_available():
                return lambda: self._show_notice(entry, ctx)
            try:
                sample = render_font_sample(path, width)
            except Exception as exc:
                return error_finish(ctx, "Font preview failed", str(exc) or type(exc).__name__)
            return lambda: self._show(entry, ctx, sample)

        return job

    def render(self, entry: FileEntry, ctx: PreviewContext) -> None:
        """Synchronous path: run the job and its finish step here."""
        run_preview_job(self.prepare(entry, ctx))

    def _sample_width(self, ctx: PreviewContext) -> int:
        if not ctx.panel_id:
            return self._DEFAULT_SAMPLE_WIDTH
        try:
            pane_width = int(dpg.get_item_rect_size(ctx.panel_id)[0])
        except Exception:
            return self._DEFAULT_SAMPLE_WIDTH
        if pane_width <= self._SAMPLE_PADDING:
            return self._DEFAULT_SAMPLE_WIDTH
        return pane_width - self._SAMPLE_PADDING

    def _header(self, entry: FileEntry, ctx: PreviewContext) -> None:
        dpg.delete_item(ctx.panel_id, children_only=True)
        self._delete_texture()
        dpg.add_text(entry.name, color=[180, 180, 255], parent=ctx.panel_id)
        dpg.add_separator(parent=ctx.panel_id)

    def _show(self, entry: FileEntry, ctx: PreviewContext, sample: FontSample) -> None:
        """Finish: upload the sample texture and show it in a scrolling pane."""
        if not ctx.panel_id:
            return
        self._header(entry, ctx)
        self._texture = dpg.add_static_texture(
            width=sample.width,
            height=sample.height,
            default_value=sample.pixels,
            parent=ctx.texture_registry(),
        )
        with dpg.child_window(parent=ctx.panel_id, height=-1, width=-1, horizontal_scrollbar=True):
            dpg.add_image(self._texture)
            if sample.truncated:
                dpg.add_text("(sample cut to fit the preview)", color=[128, 128, 128])

    def _show_notice(self, entry: FileEntry, ctx: PreviewContext) -> None:
        """Finish without Pillow: say what the sample needs."""
        if not ctx.panel_id:
            return
        self._header(entry, ctx)
        dpg.add_text("Font samples need Pillow.", color=[200, 200, 200], parent=ctx.panel_id)
        dpg.add_text("pip install dpg-navigator[preview]", color=[150, 150, 150], parent=ctx.panel_id)

    def _delete_texture(self) -> None:
        texture = self._texture
        self._texture = None
        if texture is not None and dpg.does_item_exist(texture):
            dpg.delete_item(texture)

    def clear(self) -> None:
        """Delete the sample texture (the panel has removed the image already)."""
        self._delete_texture()
