"""Preview textures, fonts and registries are freed with the dialog (audit B-3).

Opt-in (``DPG_INTEGRATION=1``). Registries are root items, so deleting the
dialog window never freed them: every image, font, PDF or PowerPoint preview
added a texture or font registry that outlived ``FileDialog.destroy()``.
"""

from __future__ import annotations

import io
import os
import shutil
import sys

import dearpygui.dearpygui as dpg
import pytest

from dpg_navigator._pdf import pdf_available
from dpg_navigator._preview_presentation import presentation_available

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
        names = [*_write_texture_previews(tmp_path)] * 2  # twice: re-showing must not add registries
        font = _system_font()
        if font is not None:
            # Last, and once: DearPyGui 2.3 can crash on the next frame when
            # fonts are deleted and a texture or a font is created in the same
            # frame, which is what leaving a font preview for another preview
            # does. Here only destroy() deletes the fonts. (Known issue, not
            # what this test is about.)
            shutil.copyfile(font, tmp_path / "sample.ttf")
            names.append("sample.ttf")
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
            # The panel's two registries and, at most, the shared icon registry.
            assert registries.count("mvAppItemType::mvFontRegistry") <= 1, registries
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
