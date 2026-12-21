"""Font sample raster for the font preview (no DearPyGui)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dpg_navigator import _preview_font
from dpg_navigator._preview_font import (
    FONT_SAMPLE_LINES,
    FONT_SAMPLE_MAX_DIMENSION,
    FONT_SAMPLE_MIN_WIDTH,
    font_sample_available,
    render_font_sample,
    wrap_text,
)


def pillow_font_file(directory: Path) -> str:
    """Write the TrueType font Pillow 10.1+ ships inside ``load_default`` to a file."""
    if not font_sample_available():
        pytest.skip("Pillow with FreeType is not installed")
    from PIL import ImageFont

    try:
        font = ImageFont.load_default(size=12)
    except TypeError:
        pytest.skip("Pillow < 10.1 has no built-in TrueType font")
    data = getattr(font, "font_bytes", b"")
    if not data:
        pytest.skip("Pillow's built-in font is not a TrueType font")
    path = directory / "pillow.ttf"
    path.write_bytes(data)
    return str(path)


@pytest.fixture
def font_file(tmp_path: Path) -> str:
    return pillow_font_file(tmp_path)


class TestSampleLines:
    def test_polish_line_has_every_diacritic(self):
        joined = "\n".join(FONT_SAMPLE_LINES)
        for ch in "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ":
            assert ch in joined, ch

    def test_punctuation_line_has_euro_and_dashes(self):
        joined = "\n".join(FONT_SAMPLE_LINES)
        for ch in "€–—…":
            assert ch in joined, ch


class TestWrapText:
    @staticmethod
    def measure(text: str) -> float:
        return float(len(text))

    def test_short_text_stays_on_one_line(self):
        assert wrap_text("ab cd", 10, self.measure) == ["ab cd"]

    def test_breaks_at_spaces(self):
        assert wrap_text("aaa bbb ccc", 7, self.measure) == ["aaa bbb", "ccc"]

    def test_a_line_may_be_exactly_the_width(self):
        assert wrap_text("aaa bbb", 7, self.measure) == ["aaa bbb"]

    def test_a_long_word_is_cut_between_characters(self):
        assert wrap_text("abcdefgh xy", 3, self.measure) == ["abc", "def", "gh", "xy"]

    def test_empty_text_gives_one_empty_line(self):
        assert wrap_text("", 10, self.measure) == [""]

    def test_no_line_is_wider_than_the_width(self):
        text = "The quick brown fox jumps over the lazy dog " * 3
        for width in (1, 4, 9, 20):
            for line in wrap_text(text, width, self.measure):
                assert len(line) <= width


class TestRenderFontSample:
    def test_draws_white_text_on_transparent_pixels(self, font_file):
        sample = render_font_sample(font_file, 600)

        assert sample.width == 600
        assert 0 < sample.height <= FONT_SAMPLE_MAX_DIMENSION
        pixels = list(sample.pixels)
        assert len(pixels) == sample.width * sample.height * 4
        alphas = pixels[3::4]
        assert max(alphas) == pytest.approx(1.0)  # some glyph pixels are solid
        assert min(alphas) == 0.0  # the background is transparent

    def test_glyph_edges_keep_their_colour(self, font_file):
        """Antialiased edges fade in alpha only, so they do not darken over the pane."""
        sample = render_font_sample(font_file, 600)
        pixels = list(sample.pixels)
        colours = {
            tuple(round(v * 255) for v in pixels[i : i + 3]) for i in range(0, len(pixels), 4) if pixels[i + 3] > 0
        }
        assert colours <= {(255, 255, 255), (140, 140, 140)}

    def test_width_is_clamped(self, font_file):
        assert render_font_sample(font_file, 5).width == FONT_SAMPLE_MIN_WIDTH
        assert render_font_sample(font_file, 10**6).width == FONT_SAMPLE_MAX_DIMENSION

    def test_a_narrow_pane_cuts_the_sample(self, font_file):
        narrow = render_font_sample(font_file, FONT_SAMPLE_MIN_WIDTH)
        wide = render_font_sample(font_file, 1600)

        assert narrow.truncated
        assert narrow.height == FONT_SAMPLE_MAX_DIMENSION
        assert not wide.truncated
        assert wide.height < FONT_SAMPLE_MAX_DIMENSION

    def test_unreadable_font_raises_oserror(self, tmp_path):
        bad = tmp_path / "bad.ttf"
        bad.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 64)
        if not font_sample_available():
            pytest.skip("Pillow with FreeType is not installed")
        with pytest.raises(OSError):
            render_font_sample(str(bad), 400)

    def test_without_freetype_it_raises_runtimeerror(self, monkeypatch, tmp_path):
        monkeypatch.setattr(_preview_font, "_freetype", False)

        assert not font_sample_available()
        with pytest.raises(RuntimeError):
            render_font_sample(str(tmp_path / "any.ttf"), 400)
