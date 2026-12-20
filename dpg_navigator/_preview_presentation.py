"""PowerPoint document loading for the preview panel.

Extracts slide content without depending on DearPyGui. Pictures are decoded
by :func:`decode_presentation_images` (Pillow, through ``_preview_limits``)
under one budget per presentation.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable

# MIT licensed
from dataclasses import dataclass
from typing import Any

from ._preview_limits import (
    PPTX_PREVIEW_MAX_IMAGE_PIXELS,
    PPTX_PREVIEW_MAX_IMAGES,
    PreviewLimitError,
    decode_preview_rgba_bytes,
)
from ._preview_registry import ooxml_exceeds_preview_limit

_log = logging.getLogger(__name__)

_Presentation: Any
try:
    from pptx import Presentation as _Presentation  # type: ignore[import-untyped]
except Exception:  # optional backend absent or incompatible (e.g. old Python)
    _Presentation = None


class PresentationPreviewError(Exception):
    """PowerPoint presentation data could not be loaded."""


@dataclass(frozen=True)
class PresentationRun:
    """Inline text with the formatting used by the preview panel."""

    text: str
    bold: bool
    italic: bool


@dataclass(frozen=True)
class PresentationParagraph:
    """Text paragraph extracted from a slide shape."""

    text: str
    level: int
    runs: list[PresentationRun]


@dataclass(frozen=True)
class PresentationTable:
    """Table rows extracted from a slide shape."""

    rows: list[list[str]]


@dataclass(frozen=True)
class PresentationShape:
    """Preview-ready shape content."""

    table: PresentationTable | None
    image_blob: bytes | None
    paragraphs: list[PresentationParagraph]


@dataclass(frozen=True)
class PresentationSlide:
    """Preview-ready slide content."""

    shapes: list[PresentationShape]
    notes: str


@dataclass(frozen=True)
class PresentationDocument:
    """Preview-ready presentation content."""

    slides: list[PresentationSlide]


def presentation_available() -> bool:
    """Return True when PowerPoint document loading is available."""
    return _Presentation is not None


def _load_notes(slide: Any) -> str:
    try:
        notes_slide = slide.notes_slide
        if notes_slide and notes_slide.notes_text_frame:
            return str(notes_slide.notes_text_frame.text.strip())
    except Exception:
        pass
    return ""


def _load_shape(shape: Any) -> PresentationShape:
    if shape.has_table:
        return PresentationShape(
            table=PresentationTable([[cell.text.strip() for cell in row.cells] for row in shape.table.rows]),
            image_blob=None,
            paragraphs=[],
        )

    image_blob = None
    if shape.shape_type is not None and hasattr(shape, "image"):
        try:
            image_blob = shape.image.blob
        except Exception:
            pass

    paragraphs = []
    if shape.has_text_frame:
        for paragraph in shape.text_frame.paragraphs:
            paragraphs.append(
                PresentationParagraph(
                    text=paragraph.text,
                    level=paragraph.level or 0,
                    runs=[
                        PresentationRun(
                            run.text,
                            bool(run.font.bold),
                            bool(run.font.italic),
                        )
                        for run in paragraph.runs
                    ],
                )
            )

    return PresentationShape(
        table=None,
        image_blob=image_blob,
        paragraphs=paragraphs,
    )


def load_presentation(
    path: str,
    *,
    presentation_loader: Callable[..., Any] | None = _Presentation,
) -> PresentationDocument:
    """Load slides, shapes, and speaker notes in display order."""
    if presentation_loader is None:
        raise PresentationPreviewError("python-pptx is not installed")
    if ooxml_exceeds_preview_limit(path):
        raise PresentationPreviewError("File too large for preview")

    try:
        presentation = presentation_loader(path)
        slides = [
            PresentationSlide(
                shapes=[_load_shape(shape) for shape in slide.shapes],
                notes=_load_notes(slide),
            )
            for slide in presentation.slides
        ]
    except Exception as exc:
        raise PresentationPreviewError(str(exc)) from exc

    return PresentationDocument(slides)


PresentationPicture = tuple[int, int, Any]
"""A decoded picture: width, height, and float RGBA pixels."""


@dataclass(frozen=True)
class PresentationImages:
    """Pictures decoded for one presentation preview.

    ``pictures`` holds every distinct picture once. ``shape_pictures`` maps a
    ``(slide index, shape index)`` pair to its entry in ``pictures``; shapes
    that use the same picture share the entry. Shapes in ``omitted`` were
    left out by the preview limits and show a placeholder. A picture shape
    in neither could not be decoded.
    """

    pictures: list[PresentationPicture]
    shape_pictures: dict[tuple[int, int], int]
    omitted: frozenset[tuple[int, int]]


NO_PRESENTATION_IMAGES = PresentationImages([], {}, frozenset())
"""Nothing decoded (no Pillow, or no pictures)."""

_OMITTED = "omitted"
_FAILED = "failed"


def decode_presentation_images(
    document: PresentationDocument,
    *,
    max_width: int,
    max_images: int | None = None,
    max_pixels: int | None = None,
    decode: Callable[..., PresentationPicture] = decode_preview_rgba_bytes,
) -> PresentationImages:
    """Decode the pictures of *document* at *max_width*, within one budget.

    Each distinct picture is decoded once, however many shapes show it
    (identical bytes count as one picture). At most *max_images* distinct
    pictures are decoded (default ``PPTX_PREVIEW_MAX_IMAGES``), together at
    most *max_pixels* decoded pixels (default ``PPTX_PREVIEW_MAX_IMAGE_PIXELS``).
    A picture is checked against the rest of the budget before it is
    decoded; one that does not fit, or that breaks a single-image limit, is
    omitted. No DearPyGui calls: this runs on a preview worker.
    """
    if max_images is None:
        max_images = PPTX_PREVIEW_MAX_IMAGES
    if max_pixels is None:
        max_pixels = PPTX_PREVIEW_MAX_IMAGE_PIXELS
    pictures: list[PresentationPicture] = []
    shape_pictures: dict[tuple[int, int], int] = {}
    omitted: set[tuple[int, int]] = set()
    # Outcome per distinct picture: an index into ``pictures``, OMITTED, or FAILED.
    outcomes: dict[bytes, int | str] = {}
    # python-pptx hands out the same bytes object for every use of one media
    # part; remember its digest so a picture used N times is hashed once.
    digests: dict[int, bytes] = {}
    used_pixels = 0

    for slide_idx, slide in enumerate(document.slides):
        for shape_idx, shape in enumerate(slide.shapes):
            blob = shape.image_blob
            if blob is None:
                continue
            key = (slide_idx, shape_idx)
            digest = digests.get(id(blob))
            if digest is None:
                digest = hashlib.blake2b(blob, digest_size=16).digest()
                digests[id(blob)] = digest
            outcome = outcomes.get(digest)
            if outcome is None:
                decoded = _decode_one(blob, decode, max_width, len(pictures) >= max_images, max_pixels - used_pixels)
                if isinstance(decoded, str):
                    outcome = decoded
                else:
                    used_pixels += decoded[0] * decoded[1]
                    pictures.append(decoded)
                    outcome = len(pictures) - 1
                outcomes[digest] = outcome
            if isinstance(outcome, int):
                shape_pictures[key] = outcome
            elif outcome == _OMITTED:
                omitted.add(key)

    return PresentationImages(pictures, shape_pictures, frozenset(omitted))


def _decode_one(
    blob: bytes,
    decode: Callable[..., PresentationPicture],
    max_width: int,
    count_reached: bool,
    pixels_left: int,
) -> PresentationPicture | str:
    """Decode one distinct picture, or say why it is not shown."""
    if count_reached or pixels_left <= 0:
        return _OMITTED
    try:
        return decode(blob, max_width=max_width, max_pixels=pixels_left)
    except PreviewLimitError:
        return _OMITTED
    except Exception:
        _log.debug("Failed to decode PPTX inline image", exc_info=True)
        return _FAILED
