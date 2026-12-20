"""Tests for PowerPoint document loading used by the preview panel."""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from dpg_navigator._preview_limits import (
    PPTX_PREVIEW_MAX_IMAGE_PIXELS,
    PPTX_PREVIEW_MAX_IMAGES,
    decode_preview_rgba_bytes,
)
from dpg_navigator._preview_presentation import (
    PresentationDocument,
    PresentationPreviewError,
    PresentationShape,
    PresentationSlide,
    decode_presentation_images,
    load_presentation,
)


class TestLoadPresentation:
    def test_loads_tables_images_text_and_notes(self):
        table_shape = SimpleNamespace(
            has_table=True,
            table=SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        cells=[
                            SimpleNamespace(text=" A "),
                            SimpleNamespace(text=" B "),
                        ]
                    ),
                ]
            ),
        )
        text_shape = SimpleNamespace(
            has_table=False,
            shape_type=1,
            image=SimpleNamespace(blob=b"image-bytes"),
            has_text_frame=True,
            text_frame=SimpleNamespace(
                paragraphs=[
                    SimpleNamespace(
                        text="Indented",
                        level=2,
                        runs=[
                            SimpleNamespace(
                                text="Indented",
                                font=SimpleNamespace(bold=True, italic=False),
                            ),
                        ],
                    ),
                ]
            ),
        )
        slide = SimpleNamespace(
            shapes=[table_shape, text_shape],
            notes_slide=SimpleNamespace(
                notes_text_frame=SimpleNamespace(text=" Speaker note "),
            ),
        )
        presentation = SimpleNamespace(slides=[slide])

        result = load_presentation(
            "sample.pptx",
            presentation_loader=lambda path: presentation,
        )

        loaded_slide = result.slides[0]
        assert loaded_slide.shapes[0].table.rows == [["A", "B"]]
        assert loaded_slide.shapes[1].image_blob == b"image-bytes"
        assert loaded_slide.shapes[1].paragraphs[0].level == 2
        assert loaded_slide.shapes[1].paragraphs[0].runs[0].bold is True
        assert loaded_slide.notes == "Speaker note"

    def test_missing_notes_are_ignored(self):
        slide = SimpleNamespace(shapes=[])
        presentation = SimpleNamespace(slides=[slide])

        result = load_presentation(
            "sample.pptx",
            presentation_loader=lambda path: presentation,
        )

        assert result.slides[0].notes == ""

    def test_missing_backend_raises_preview_error(self):
        with pytest.raises(PresentationPreviewError):
            load_presentation("sample.pptx", presentation_loader=None)

    def test_rejects_oversized_file(self):
        with (
            patch("dpg_navigator._preview_presentation.ooxml_exceeds_preview_limit", return_value=True),
            pytest.raises(PresentationPreviewError, match="too large"),
        ):
            load_presentation("huge.pptx", presentation_loader=lambda path: None)


# ── Picture decoding under one budget per presentation (audit A-6) ──


def _png(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    image.new("RGB", (width, height), color).save(buf, "PNG")
    return buf.getvalue()


def _deck(tmp_path, pictures: list[bytes], uses: list[int]) -> PresentationDocument:
    """A real .pptx with one slide per entry of *uses* showing ``pictures[i]``."""
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    from dpg_navigator._availability import _Presentation

    prs = pptx.Presentation()
    for index in uses:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(io.BytesIO(pictures[index]), Inches(0), Inches(0), height=Inches(1))
    path = tmp_path / "deck.pptx"
    prs.save(path)
    return load_presentation(str(path), presentation_loader=_Presentation)


class _CountingDecode:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, blob: bytes, **kwargs: Any) -> tuple[int, int, Any]:
        self.calls.append(kwargs)
        return decode_preview_rgba_bytes(blob, **kwargs)


def _fake_document(blobs: list[bytes | None]) -> PresentationDocument:
    shapes = [PresentationShape(table=None, image_blob=blob, paragraphs=[]) for blob in blobs]
    return PresentationDocument([PresentationSlide(shapes=shapes, notes="")])


class TestDecodePresentationImages:
    def test_one_picture_used_many_times_is_decoded_once(self, tmp_path):
        """The audit file: 20 uses of one 1000x8000 PNG decoded 20 times (879 MiB)."""
        pytest.importorskip("numpy")
        document = _deck(tmp_path, [_png(1000, 8000, (200, 30, 30))], [0] * 20)
        decode = _CountingDecode()

        images = decode_presentation_images(document, max_width=600, decode=decode)

        assert len(decode.calls) == 1
        assert len(images.pictures) == 1
        assert images.shape_pictures == {(slide, 0): 0 for slide in range(20)}
        assert images.omitted == frozenset()
        width, height, data = images.pictures[0]
        assert (width, height) == (600, 4800)
        assert len(data) == 600 * 4800 * 4

    def test_identical_bytes_in_separate_objects_count_once(self):
        blob = _png(4, 4, (1, 2, 3))
        decode = _CountingDecode()

        images = decode_presentation_images(
            _fake_document([blob, bytes(bytearray(blob)), None]), max_width=100, decode=decode
        )

        assert len(decode.calls) == 1
        assert images.shape_pictures == {(0, 0): 0, (0, 1): 0}

    def test_pixel_budget_is_respected_and_the_rest_omitted(self, tmp_path):
        colors = [(i * 40, 0, 0) for i in range(5)]
        document = _deck(tmp_path, [_png(100, 100, color) for color in colors], [0, 1, 2, 3, 4, 0])
        decode = _CountingDecode()
        from dpg_navigator import _preview_limits

        with patch.object(_preview_limits, "_shrunk_rgba_float", wraps=_preview_limits._shrunk_rgba_float) as convert:
            images = decode_presentation_images(document, max_width=200, max_pixels=25_000, decode=decode)

        assert sum(w * h for w, h, _ in images.pictures) <= 25_000
        assert len(images.pictures) == 2  # 10,000 px each
        assert images.omitted == {(2, 0), (3, 0), (4, 0)}
        assert images.shape_pictures == {(0, 0): 0, (1, 0): 1, (5, 0): 0}
        # Each new picture is checked against what is left of the budget...
        assert [call["max_pixels"] for call in decode.calls] == [25_000, 15_000, 5_000, 5_000, 5_000]
        # ...and the ones that do not fit are refused from their size alone.
        assert convert.call_count == 2

    def test_a_smaller_picture_still_fits_after_a_big_one_is_omitted(self):
        big, small = _png(300, 300, (9, 9, 9)), _png(10, 10, (8, 8, 8))

        images = decode_presentation_images(_fake_document([big, small]), max_width=1000, max_pixels=1_000)

        assert images.omitted == {(0, 0)}
        assert images.shape_pictures == {(0, 1): 0}
        assert images.pictures[0][:2] == (10, 10)

    def test_image_count_limit(self, tmp_path):
        blobs = [_png(8, 8, (i, i, i)) for i in range(4)]
        decode = _CountingDecode()

        images = decode_presentation_images(
            _fake_document([*blobs, blobs[0], blobs[3]]), max_width=100, max_images=2, decode=decode
        )

        assert len(decode.calls) == 2
        assert len(images.pictures) == 2
        assert images.shape_pictures == {(0, 0): 0, (0, 1): 1, (0, 4): 0}
        assert images.omitted == {(0, 2), (0, 3), (0, 5)}

    def test_broken_picture_is_neither_shown_nor_retried(self):
        decode = _CountingDecode()

        images = decode_presentation_images(
            _fake_document([b"not an image", b"not an image"]), max_width=100, decode=decode
        )

        assert len(decode.calls) == 1
        assert images.pictures == []
        assert images.shape_pictures == {}
        assert images.omitted == frozenset()

    def test_picture_over_the_single_image_limit_is_omitted(self):
        header_only = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + (9000).to_bytes(4, "big") * 2 + b"\x00" * 8

        images = decode_presentation_images(_fake_document([header_only]), max_width=100)

        assert images.omitted == {(0, 0)}

    def test_defaults_are_the_documented_limits(self):
        assert PPTX_PREVIEW_MAX_IMAGES == 64
        assert PPTX_PREVIEW_MAX_IMAGE_PIXELS == 16 * 1024 * 1024
