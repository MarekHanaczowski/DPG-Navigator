"""Font sample raster for the font preview (GUI-free).

The preview draws its sample lines with Pillow's FreeType renderer into an
RGBA image, which the renderer shows as a texture. It used to load the file
into DearPyGui as four fonts and delete them again when the preview changed;
on DearPyGui 2.3 (ImGui 1.92) removing fonts from the atlas segfaulted the
following frames, in about half of the switches from one font preview to
another and even when many fonts were deleted at once in a quiet moment. A
texture keeps the preview away from the font atlas altogether.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._optional import OptionalModule, as_optional
from ._preview_limits import IMAGE_PREVIEW_TEXTURE_MAX_DIMENSION, rgba_to_float

_Image: OptionalModule | None
_ImageDraw: OptionalModule | None
_ImageFont: OptionalModule | None
_freetype: bool
try:
    from PIL import Image as _Image_mod
    from PIL import ImageDraw as _ImageDraw_mod
    from PIL import ImageFont as _ImageFont_mod
    from PIL import features as _features

    _Image = as_optional(_Image_mod)
    _ImageDraw = as_optional(_ImageDraw_mod)
    _ImageFont = as_optional(_ImageFont_mod)
    _freetype = bool(_features.check("freetype2"))
except Exception:
    _Image = None
    _ImageDraw = None
    _ImageFont = None
    _freetype = False

FONT_SAMPLE_SIZES: tuple[int, ...] = (16, 24, 36, 48)
"""Pixel sizes the sample is drawn at, one block each."""

# Built with \u escapes so the file encoding cannot corrupt the Polish line.
FONT_SAMPLE_LINES: tuple[str, ...] = (
    "The quick brown fox jumps over the lazy dog.",
    "0123456789 !@#$%&*()[]{}.,;:?'\"",
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
    # Zazółć gęślą jaźń — ĄĆĘŁŃÓŚŹŻ ąćęłńóśźż
    (
        "Zaz\u00f3\u0142\u0107 g\u0119\u015bl\u0105 ja\u017a\u0144"
        " \u2014 \u0104\u0106\u0118\u0141\u0143\u00d3\u015a\u0179\u017b"
        " \u0105\u0107\u0119\u0142\u0144\u00f3\u015b\u017a\u017c"
    ),
    # Euro €  •  en–dash  — em—dash  … ellipsis
    "Euro \u20ac  \u2022  en\u2013dash  \u2014 em\u2014dash  \u2026 ellipsis",
)

FONT_SAMPLE_MAX_DIMENSION = IMAGE_PREVIEW_TEXTURE_MAX_DIMENSION
"""Width and height cap of the sample texture; taller samples are cut."""

FONT_SAMPLE_MIN_WIDTH = 64

_TEXT_RGB = (255, 255, 255)
_LABEL_RGB = (140, 140, 140)
_LABEL_SIZE = 13
_MARGIN = 4
_LABEL_GAP = 4
_BLOCK_GAP = 12
_LINE_SPACING = 1.15


@dataclass(frozen=True)
class FontSample:
    """The drawn sample: float RGBA pixels, row-major, ready for a static texture."""

    width: int
    height: int
    pixels: Any
    truncated: bool
    """True when the lines did not fit under ``FONT_SAMPLE_MAX_DIMENSION``."""


def font_sample_available() -> bool:
    """True when Pillow with FreeType support can draw font samples."""
    return _Image is not None and _ImageFont is not None and _freetype


def wrap_text(text: str, width: float, measure: Callable[[str], float]) -> list[str]:
    """Break *text* into lines no wider than *width* (greedy, at spaces).

    A word wider than *width* on its own is broken between characters.
    *measure* returns the drawn width of a string.
    """
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = word if not current else f"{current} {word}"
        if measure(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        while word and measure(word) > width:
            cut = 1
            while cut < len(word) and measure(word[: cut + 1]) <= width:
                cut += 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    if current or not lines:
        lines.append(current)
    return lines


def render_font_sample(path: str, width: int) -> FontSample:
    """Draw the sample lines in the font at *path*, wrapped to *width* pixels.

    Raises ``RuntimeError`` without Pillow/FreeType and ``OSError`` when
    FreeType cannot read the file. Runs on a worker thread.
    """
    if not font_sample_available() or _Image is None or _ImageDraw is None or _ImageFont is None:
        raise RuntimeError("Font samples need Pillow with FreeType")
    width = max(FONT_SAMPLE_MIN_WIDTH, min(int(width), FONT_SAMPLE_MAX_DIMENSION))
    text_width = width - 2 * _MARGIN
    fonts = [_ImageFont.truetype(path, size) for size in FONT_SAMPLE_SIZES]
    label_font = _label_font(_ImageFont)
    label_height = _text_height(label_font, "-- 48px --")

    # (top, text, font, is_label) for every line, laid out before drawing.
    placed: list[tuple[int, str, Any, bool]] = []
    top = _MARGIN
    for font, size in zip(fonts, FONT_SAMPLE_SIZES, strict=True):
        placed.append((top, f"-- {size}px --", label_font, True))
        top += label_height + _LABEL_GAP
        ascent, descent = font.getmetrics()
        line_height = max(1, int((ascent + descent) * _LINE_SPACING))
        for text in FONT_SAMPLE_LINES:
            for line in wrap_text(text, text_width, font.getlength):
                placed.append((top, line, font, False))
                top += line_height
        top += _BLOCK_GAP

    truncated = top > FONT_SAMPLE_MAX_DIMENSION
    height = max(1, min(top, FONT_SAMPLE_MAX_DIMENSION))
    # Coverage masks, then colour: drawing straight onto a transparent RGBA
    # image would blend the glyph edges with black and darken them.
    text_mask = _Image.new("L", (width, height), 0)
    label_mask = _Image.new("L", (width, height), 0)
    text_draw = _ImageDraw.Draw(text_mask)
    label_draw = _ImageDraw.Draw(label_mask)
    for line_top, line, font, is_label in placed:
        if line_top >= height:
            break
        (label_draw if is_label else text_draw).text((_MARGIN, line_top), line, font=font, fill=255)

    image = _Image.new("RGBA", (width, height), (*_TEXT_RGB, 0))
    image.putalpha(text_mask)
    labels = _Image.new("RGBA", (width, height), (*_LABEL_RGB, 0))
    labels.putalpha(label_mask)
    image = _Image.alpha_composite(image, labels)
    out_w, out_h, pixels = rgba_to_float(image)
    return FontSample(out_w, out_h, pixels, truncated)


def _label_font(image_font: Any) -> Any:
    """Pillow's built-in font for the size labels: FreeType at 13 px on Pillow
    10.1+, the small bitmap font before that."""
    try:
        return image_font.load_default(size=_LABEL_SIZE)
    except TypeError:
        return image_font.load_default()


def _text_height(font: Any, sample: str) -> int:
    """Drawn height of *sample* in *font* (bitmap or FreeType)."""
    return max(1, int(font.getbbox(sample)[3]))
