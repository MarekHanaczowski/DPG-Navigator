"""Preview textures, fonts and their registries are freed (audit B-3).

DearPyGui is mocked. Registries are root items: deleting the dialog window
does not free them, so the preview panel owns one texture and one font
registry, gives every texture and font to them, and deletes them in
``destroy()``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest

from dpg_navigator._preview import PreviewPanel
from dpg_navigator._preview_registry import PreviewCapabilities, PreviewKind
from dpg_navigator._types import DialogConfig, FileEntry
from dpg_navigator.renderers._base import PreviewContext
from dpg_navigator.renderers.image import ImageRenderer


def _entry(name: str, path: str | None = None) -> FileEntry:
    return FileEntry(name, path or f"/data/{name}", is_dir=False, size_bytes=10, modified_time=0.0, is_hidden=False)


class _FakeDPG:
    """Enough of DearPyGui to follow item lifetimes by tag/id."""

    def __init__(self) -> None:
        self.items: dict[Any, Any] = {}
        self.calls: list[tuple[str, Any]] = []
        self._next = 1000

    def _new(self, tag: Any = None, parent: Any = None) -> Any:
        if tag is None:
            self._next += 1
            tag = self._next
        self.items[tag] = parent
        return tag

    def does_item_exist(self, item: Any) -> bool:
        return item in self.items

    def add_texture_registry(self, tag: Any = None) -> Any:
        self.calls.append(("add_texture_registry", tag))
        return self._new(tag)

    def add_font_registry(self, tag: Any = None) -> Any:
        self.calls.append(("add_font_registry", tag))
        return self._new(tag)

    def add_static_texture(self, *, width: int, height: int, default_value: Any, tag: Any = None, parent: Any) -> Any:
        assert parent in self.items, "texture parent must be an existing registry"
        self.calls.append(("add_static_texture", tag))
        return self._new(tag, parent)

    def delete_item(self, item: Any, children_only: bool = False) -> None:
        self.calls.append(("delete_item", (item, children_only)))
        if children_only:
            for child in [key for key, parent in self.items.items() if parent == item]:
                self.delete_item(child)
            return
        for child in [key for key, parent in self.items.items() if parent == item]:
            self.delete_item(child)
        self.items.pop(item, None)

    def add_drawlist(self, *, width: int, height: int, parent: Any) -> Any:
        return self._new(None, parent)

    def draw_image(self, texture: Any, *, pmin: Any, pmax: Any, parent: Any) -> Any:
        assert texture in self.items
        return self._new(None, parent)

    def get_item_rect_size(self, item: Any) -> tuple[int, int]:
        return (400, 300)


@pytest.fixture
def fake_dpg():
    fake = _FakeDPG()
    fake.items[7] = None  # the preview child window
    with (
        patch("dpg_navigator._preview.dpg", fake),
        patch("dpg_navigator.renderers.image.dpg", fake),
    ):
        yield fake


@pytest.fixture
def panel(fake_dpg):
    p = PreviewPanel(DialogConfig(tag="res_test"), preview_width=300, show=True)
    p.attach(table_wrapper=5, panel_id=7)
    return p


def _show_image(panel: PreviewPanel, name: str = "a.png") -> ImageRenderer:
    """Route a picture to the real ImageRenderer with its decode stubbed."""
    renderer = panel._renderers[PreviewKind.IMAGE]
    assert isinstance(renderer, ImageRenderer)

    def prepare(entry: FileEntry, ctx: PreviewContext) -> Any:
        return lambda: lambda: renderer._show(ctx, 64, 32, [0.0] * (64 * 32 * 4))

    with patch.object(renderer, "prepare", side_effect=prepare):
        panel.update(_entry(name))
    return renderer


class TestImageTexture:
    def test_texture_goes_into_the_panel_registry(self, panel, fake_dpg):
        _show_image(panel)

        assert fake_dpg.items["_preview_tex_res_test"] == "_preview_textures_res_test"
        assert fake_dpg.items["_preview_textures_res_test"] is None  # a root item

    def test_clear_deletes_the_texture_after_the_drawlist(self, panel, fake_dpg):
        _show_image(panel)
        fake_dpg.calls.clear()

        panel.clear()

        deletes = [args for name, args in fake_dpg.calls if name == "delete_item"]
        assert deletes.index((7, True)) < deletes.index(("_preview_tex_res_test", False))
        assert "_preview_tex_res_test" not in fake_dpg.items
        assert panel.ctx.image_cache is None

    def test_registry_is_made_once_for_many_previews(self, panel, fake_dpg):
        for index in range(4):
            _show_image(panel, f"{index}.png")
            panel.update(None)

        registries = [args for name, args in fake_dpg.calls if name == "add_texture_registry"]
        assert registries == ["_preview_textures_res_test"]
        assert "_preview_tex_res_test" not in fake_dpg.items

    def test_renderer_clear_without_a_texture_is_harmless(self, fake_dpg):
        ImageRenderer().clear()


class TestPanelDestroy:
    def test_destroy_deletes_registries_and_what_is_left_in_them(self, panel, fake_dpg):
        _show_image(panel)
        panel.ctx.font_registry()
        leftover = fake_dpg.add_static_texture(
            width=1, height=1, default_value=[0.0] * 4, parent=panel.ctx.texture_registry()
        )

        panel.destroy()

        for item in ("_preview_textures_res_test", "_preview_fonts_res_test", "_preview_tex_res_test", leftover):
            assert item not in fake_dpg.items, item
        assert set(fake_dpg.items) == {7}

    def test_destroy_without_previews_creates_nothing(self, panel, fake_dpg):
        panel.destroy()

        assert not [name for name, _ in fake_dpg.calls if name.startswith("add_")]

    def test_pptx_textures_are_deleted_on_clear(self, panel, fake_dpg):
        textures = [
            fake_dpg.add_static_texture(width=1, height=1, default_value=[0.0] * 4, parent=panel.ctx.texture_registry())
            for _ in range(3)
        ]
        panel.ctx.pptx_textures.extend(textures)

        panel.clear()

        assert not any(texture in fake_dpg.items for texture in textures)
        assert panel.ctx.pptx_textures == []

    def test_context_without_a_panel_falls_back_to_the_container_stack(self):
        ctx = PreviewContext(panel_id=1, table_wrapper=2, config_tag="x", capabilities=PreviewCapabilities())
        assert ctx.texture_registry() == 0
        assert ctx.font_registry() == 0


class TestFontRegistry:
    def test_fonts_load_into_the_panel_font_registry(self, tmp_path):
        from dpg_navigator.renderers.font import _FONT_SIZES, FontRenderer

        font = tmp_path / "f.ttf"
        font.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 64)
        ctx = PreviewContext(panel_id=1, table_wrapper=2, config_tag="x", capabilities=PreviewCapabilities())
        ctx.font_registry = MagicMock(return_value="panel_fonts")
        with patch("dpg_navigator.renderers.font.dpg") as mock_dpg:
            FontRenderer().render(_entry("f.ttf", str(font)), ctx)

        mock_dpg.font_registry.assert_not_called()
        assert mock_dpg.push_container_stack.call_args_list == [call("panel_fonts")]
        mock_dpg.pop_container_stack.assert_called_once_with()
        assert mock_dpg.font.call_count == len(_FONT_SIZES)

    def test_container_stack_is_popped_when_a_font_fails(self, tmp_path):
        from dpg_navigator.renderers.font import FontRenderer

        font = tmp_path / "f.ttf"
        font.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 64)
        ctx = PreviewContext(panel_id=1, table_wrapper=2, config_tag="x", capabilities=PreviewCapabilities())
        ctx.font_registry = MagicMock(return_value="panel_fonts")
        ctx.on_show_error = MagicMock()
        with patch("dpg_navigator.renderers.font.dpg") as mock_dpg:
            mock_dpg.font.side_effect = RuntimeError("bad font")
            FontRenderer().render(_entry("f.ttf", str(font)), ctx)

        mock_dpg.pop_container_stack.assert_called_once_with()
        ctx.on_show_error.assert_called_once()


class TestPdfTexture:
    @pytest.fixture
    def pdf_dpg(self):
        pytest.importorskip("numpy")
        with patch("dpg_navigator._pdf.dpg") as m:
            import ctypes

            m.mvBuffer = lambda size: (ctypes.c_float * size)()
            m.does_item_exist.return_value = True
            m.add_raw_texture.return_value = 4242
            m.add_texture_registry.return_value = 77
            yield m

    def test_raw_texture_goes_into_the_given_registry(self, pdf_dpg):
        from dpg_navigator._pdf import PDFRenderer

        renderer = PDFRenderer("t", texture_registry="panel_textures")
        renderer._recreate_texture(10, 10)
        renderer.close()

        assert pdf_dpg.add_raw_texture.call_args.kwargs["parent"] == "panel_textures"
        pdf_dpg.texture_registry.assert_not_called()
        pdf_dpg.add_texture_registry.assert_not_called()
        assert call(4242) in pdf_dpg.delete_item.call_args_list
        assert call("panel_textures") not in pdf_dpg.delete_item.call_args_list

    def test_standalone_renderer_owns_and_deletes_one_registry(self, pdf_dpg):
        from dpg_navigator._pdf import PDFRenderer

        renderer = PDFRenderer("t")
        renderer._recreate_texture(10, 10)
        renderer._recreate_texture(20, 20)  # a resize reuses the registry
        renderer.close()

        pdf_dpg.add_texture_registry.assert_called_once_with()
        assert {c.kwargs["parent"] for c in pdf_dpg.add_raw_texture.call_args_list} == {77}
        assert call(77) in pdf_dpg.delete_item.call_args_list

    def test_document_renderer_passes_the_panel_registry(self):
        from dpg_navigator.renderers.document import DocumentRenderer

        ctx = PreviewContext(panel_id=1, table_wrapper=2, config_tag="t", capabilities=PreviewCapabilities())
        ctx.texture_registry = MagicMock(return_value="panel_textures")
        with (
            patch("dpg_navigator.renderers.document.dpg") as mock_dpg,
            patch("dpg_navigator.renderers.document.PDFRenderer") as pdf_cls,
        ):
            mock_dpg.get_item_rect_size.return_value = (400, 300)
            pdf_cls.return_value.show_page.return_value = (0, 1)
            DocumentRenderer(lambda p, o: (None, False)).render(_entry("a.pdf"), ctx)

        pdf_cls.assert_called_once_with("t", texture_registry="panel_textures")


class TestIconRegistry:
    @pytest.fixture(autouse=True)
    def _reset_shared(self):
        from dpg_navigator._icons import IconRegistry

        saved = (IconRegistry._shared_tags, IconRegistry._shared_users, IconRegistry._shared_registry)
        IconRegistry._shared_tags, IconRegistry._shared_users, IconRegistry._shared_registry = {}, 0, None
        yield
        IconRegistry._shared_tags, IconRegistry._shared_users, IconRegistry._shared_registry = saved

    def test_shared_icons_use_one_registry_freed_with_the_last_user(self, tmp_path):
        from dpg_navigator._icons import IconRegistry

        fake = _FakeDPG()
        fake.load_image = lambda path: (1, 1, 4, [0.0] * 4)  # type: ignore[attr-defined]
        with patch("dpg_navigator._icons.dpg", fake):
            first, second = IconRegistry("a", str(tmp_path)), IconRegistry("b", str(tmp_path))
            first.load_all()
            second.load_all()
            registries = [args for name, args in fake.calls if name == "add_texture_registry"]
            assert len(registries) == 1
            registry = IconRegistry._shared_registry
            assert registry in fake.items

            first.destroy()
            assert registry in fake.items  # still in use by the second dialog
            second.destroy()

        assert fake.items == {}
        assert IconRegistry._shared_registry is None

    def test_registry_is_not_kept_when_no_icon_loads(self, tmp_path):
        from dpg_navigator._icons import IconRegistry

        fake = _FakeDPG()

        def broken(path: str) -> Any:
            raise RuntimeError("missing icon")

        fake.load_image = broken  # type: ignore[attr-defined]
        with patch("dpg_navigator._icons.dpg", fake):
            registry = IconRegistry("a", str(tmp_path))
            registry.load_all()

        assert fake.items == {}
        assert IconRegistry._shared_registry is None
