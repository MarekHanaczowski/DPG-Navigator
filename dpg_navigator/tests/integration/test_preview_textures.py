"""Preview textures and registries are freed with the dialog (audit B-3).

Opt-in (``DPG_INTEGRATION=1``). Registries are root items, so deleting the
dialog window never freed them: every image, font, PDF or PowerPoint preview
added a texture or font registry that outlived ``FileDialog.destroy()``. The
font preview now shows a texture and creates no DearPyGui font at all.
"""

from __future__ import annotations

import io
import os
import shutil
import sys

import dearpygui.dearpygui as dpg
import pytest

from dpg_navigator._pdf import pdf_available
from dpg_navigator._preview_font import font_sample_available
from dpg_navigator._preview_presentation import presentation_available
from dpg_navigator._preview_registry import PreviewKind
from dpg_navigator.renderers.font import FontRenderer

from .dpg_harness import entry_named, make_dialog, pump, show_preview

pytestmark = pytest.mark.integration

_REGISTRY_TYPES = frozenset({"mvAppItemType::mvTextureRegistry", "mvAppItemType::mvFontRegistry"})
_RESOURCE_TYPES = _REGISTRY_TYPES | {
    "mvAppItemType::mvStaticTexture",
    "mvAppItemType::mvDynamicTexture",
    "mvAppItemType::mvRawTexture",
    "mvAppItemType::mvFont",
}
_PREVIEW_ALIASES = ("_preview_tex_", "_preview_textures_", "_preview_fonts_", "_pptx_tex_")


def _resources() -> dict[int, str]:
    """Every texture, font and registry item, by id, with its type."""
    found = {}
    for item in dpg.get_all_items():
        kind = dpg.get_item_type(item)
        if kind in _RESOURCE_TYPES:
            found[item] = kind
    return found


def _system_font() -> str | None:
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        candidates = [os.path.join(windir, "Fonts", name) for name in ("arial.ttf", "segoeui.ttf", "tahoma.ttf")]
    elif sys.platform == "darwin":
        candidates = [
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf",
            "/System/Library/Fonts/Geneva.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        ]
    return next((path for path in candidates if os.path.isfile(path)), None)


def _write_texture_previews(tmp_path) -> list[str]:
    """Files for every preview that makes a texture; returns their names."""
    from PIL import Image

    names = []
    for name, color in (("red.png", (200, 0, 0)), ("green.png", (0, 200, 0))):
        Image.new("RGB", (160, 90), color).save(tmp_path / name)
        names.append(name)
    if pdf_available():
        Image.new("RGB", (200, 280), (255, 255, 255)).save(tmp_path / "page.pdf")
        names.insert(1, "page.pdf")
    if presentation_available():
        import pptx
        from pptx.util import Inches

        picture = io.BytesIO()
        Image.new("RGB", (120, 80), (0, 0, 200)).save(picture, "PNG")
        prs = pptx.Presentation()
        for _ in range(3):  # one picture on three slides: one texture
            picture.seek(0)
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            slide.shapes.add_picture(picture, Inches(1), Inches(1), width=Inches(2))
        prs.save(tmp_path / "deck.pptx")
        names.append("deck.pptx")
    return names


class TestPreviewResourcesAreFreed:
    def test_previews_leave_no_texture_font_or_registry_after_destroy(self, dpg_viewport, tmp_path):
        pytest.importorskip("PIL.Image")
        names = _write_texture_previews(tmp_path)
        font = _system_font()
        if font is not None:
            shutil.copyfile(font, tmp_path / "sample.ttf")
            names.append("sample.ttf")
        names *= 2  # twice: re-showing must not add registries
        before = _resources()

        dialog = make_dialog(tmp_path)
        try:
            dialog.show()
            pump()
            for name in names:
                show_preview(dialog, entry_named(dialog, name))
                pump(2)

            created = {item: kind for item, kind in _resources().items() if item not in before}
            registries = sorted(kind for kind in created.values() if kind in _REGISTRY_TYPES)
            # The panel's registry and, at most, the shared icon registry.
            assert "mvAppItemType::mvFontRegistry" not in registries, registries
            assert "mvAppItemType::mvFont" not in created.values()
            assert registries.count("mvAppItemType::mvTextureRegistry") <= 2, registries
            assert dpg.does_item_exist(f"_preview_textures_{dialog.tag}")
        finally:
            dialog.destroy()
            pump()

        leftover = {item: kind for item, kind in _resources().items() if item not in before}
        assert leftover == {}, [(item, kind, dpg.get_item_alias(item)) for item, kind in leftover.items()]
        assert [alias for alias in dpg.get_aliases() if alias.startswith(_PREVIEW_ALIASES)] == []

    def test_clearing_an_image_preview_frees_its_texture(self, dpg_viewport, tmp_path):
        pytest.importorskip("PIL.Image")
        from PIL import Image

        Image.new("RGB", (64, 64), (10, 20, 30)).save(tmp_path / "pic.png")
        (tmp_path / "folder").mkdir()
        dialog = make_dialog(tmp_path)
        try:
            dialog.show()
            pump()
            show_preview(dialog, entry_named(dialog, "pic.png"))
            pump(2)
            texture = f"_preview_tex_{dialog.tag}"
            assert dpg.does_item_exist(texture)

            # A folder clears the panel; only the image renderer can free its texture.
            dialog._preview.update(entry_named(dialog, "folder"))
            pump(2)
            assert not dpg.does_item_exist(texture)
        finally:
            dialog.destroy()
            pump()


class TestFontPreviews:
    def test_switching_font_previews_frame_by_frame_creates_no_font(self, dpg_viewport, tmp_path):
        """DearPyGui 2.3 crashed when a font preview's fonts were deleted near
        the next one's creation (about half of the font-to-font switches). The
        preview now draws the sample into a texture and loads no font."""
        if not font_sample_available():
            pytest.skip("Pillow with FreeType is not installed")
        font = _system_font()
        if font is None:
            pytest.skip("no system font to preview")
        for name in ("a.ttf", "b.ttf", "c.ttf"):
            shutil.copyfile(font, tmp_path / name)
        (tmp_path / "note.txt").write_text("plain text", encoding="utf-8")
        before = _resources()

        dialog = make_dialog(tmp_path)
        try:
            dialog.show()
            pump()
            # One frame each: most loads are replaced before they finish.
            for name in ("a.ttf", "b.ttf", "a.ttf", "note.txt", "c.ttf", "b.ttf", "note.txt", "a.ttf"):
                dialog._preview.update(entry_named(dialog, name))
                pump(1)
            show_preview(dialog, entry_named(dialog, "c.ttf"))
            pump(2)

            renderer = dialog._preview._renderers[PreviewKind.FONT]
            assert isinstance(renderer, FontRenderer)
            texture = renderer._texture
            assert texture is not None and dpg.does_item_exist(texture)
            registry = dpg.get_alias_id(f"_preview_textures_{dialog.tag}")
            parent = dpg.get_item_parent(texture)  # an id on DearPyGui 2.2, the alias on 2.3
            assert (dpg.get_alias_id(parent) if isinstance(parent, str) else parent) == registry
            created = {item: kind for item, kind in _resources().items() if item not in before}
            assert "mvAppItemType::mvFont" not in created.values()
            assert "mvAppItemType::mvFontRegistry" not in created.values()
            # Only the shown sample is left in the panel; the earlier ones were deleted.
            assert dpg.get_item_children(registry, 1) == [texture]
        finally:
            dialog.destroy()
            pump()
