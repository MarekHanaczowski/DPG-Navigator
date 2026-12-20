"""Tests for safe/trusted HTML preparation, Chrome sessions, and handoff."""

from __future__ import annotations

import os
import random
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import dpg_navigator._html as htmlmod
from dpg_navigator._html import (
    _BG_COLOR_RGBA,
    _CHROME_TIMEOUT,
    HTMLRenderer,
    _auto_trim,
    _chrome_custom_flags,
    _chrome_popen_run,
    _ChromeCancelled,
    _clear_marker,
    _ensure_chromium_run_hook,
    _inject_helpers,
    _is_headless_shell,
    _looks_vertically_clipped,
    _PendingRender,
    _prepare_safe_document,
    _read_overflow_marker,
    _resolve_chrome_executable,
    chrome_available,
    html_available,
)


@pytest.fixture(autouse=True)
def mock_html_dpg():
    """Never let GUI-free unit tests call an uninitialized real DPG context."""
    with patch.object(htmlmod, "dpg") as mock_dpg:
        mock_dpg.get_frame_count.return_value = 10
        mock_dpg.does_item_exist.return_value = False
        yield mock_dpg


@pytest.fixture(autouse=True)
def reset_html_class_state():
    HTMLRenderer._chrome_procs.clear()
    HTMLRenderer._poll_targets.clear()
    HTMLRenderer._poll_armed = False
    htmlmod._chrome_owner.renderer = None
    htmlmod._chrome_owner.generation = None
    htmlmod._chrome_available_cache = None
    htmlmod._chrome_executable_cache = None
    yield
    HTMLRenderer._chrome_procs.clear()
    HTMLRenderer._poll_targets.clear()
    HTMLRenderer._poll_armed = False
    htmlmod._chrome_owner.renderer = None
    htmlmod._chrome_owner.generation = None
    htmlmod._chrome_available_cache = None
    htmlmod._chrome_executable_cache = None


def _fake_session(tmp_path):
    return SimpleNamespace(
        hti=MagicMock(),
        output_path=str(tmp_path),
        input_path=str(tmp_path),
        cleanup=MagicMock(),
    )


class TestChromeAvailable:
    """chrome_available() uses a disposable session and caches the result."""

    def test_false_when_html_deps_missing(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=False),
        ):
            assert chrome_available() is False

    def test_true_when_executable_resolves(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=True),
            patch.object(htmlmod, "_discover_chrome_executable", return_value=r"C:\chrome.exe"),
        ):
            assert chrome_available() is True

    def test_false_when_executable_missing(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=True),
            patch.object(htmlmod, "_discover_chrome_executable", return_value=None),
        ):
            assert chrome_available() is False

    def test_false_when_resolution_raises(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=True),
            patch.object(htmlmod, "_discover_chrome_executable", side_effect=RuntimeError),
        ):
            assert chrome_available() is False

    def test_result_is_cached(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=True),
            patch.object(htmlmod, "_discover_chrome_executable", return_value="/usr/bin/chromium") as discover,
        ):
            assert chrome_available() is True
            assert chrome_available() is True
            discover.assert_called_once()

    def test_false_result_is_not_cached(self):
        with (
            patch.object(htmlmod, "_chrome_available_cache", None),
            patch.object(htmlmod, "html_available", return_value=True),
            patch.object(htmlmod, "_discover_chrome_executable", side_effect=[None, "/usr/bin/chromium"]) as discover,
        ):
            assert chrome_available() is False
            assert chrome_available() is True
            assert discover.call_count == 2


class TestChromeFlagsAndSessions:
    def test_safe_flags_block_network_without_noop_js_switches(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DPG_CHROME_NO_SANDBOX", raising=False)
        flags = _chrome_custom_flags(str(tmp_path), trusted=False)
        assert "--blink-settings=scriptEnabled=false" not in flags
        assert "--disable-javascript" not in flags
        assert "--proxy-server=http://127.0.0.1:1" in flags
        assert "--proxy-bypass-list=<-loopback>" in flags
        assert "--block-new-web-contents" in flags
        assert "--disable-gpu" in flags
        assert "--no-sandbox" not in flags

    def test_trusted_flags_allow_resources_but_keep_isolation(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DPG_CHROME_NO_SANDBOX", raising=False)
        flags = _chrome_custom_flags(str(tmp_path), trusted=True)
        assert not any(flag.startswith("--proxy-server=") for flag in flags)
        assert "--block-new-web-contents" in flags
        assert f"--user-data-dir={tmp_path}" in flags
        assert f"--crash-dumps-dir={tmp_path}" in flags

    def test_no_sandbox_is_only_explicit_environment_opt_in(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DPG_CHROME_NO_SANDBOX", "1")
        flags = _chrome_custom_flags(str(tmp_path), trusted=False)
        assert "--no-sandbox" in flags
        assert "--disable-setuid-sandbox" in flags
        assert "--disable-dev-shm-usage" in flags
        assert "--no-zygote" in flags
        assert "--virtual-time-budget=10000" in flags
        assert "--disable-gpu" not in flags

    def test_create_session_isolates_all_chrome_paths_under_one_root(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DPG_CHROME_BIN", raising=False)
        monkeypatch.delenv("CHROME_BIN", raising=False)
        monkeypatch.delenv("CHROME_PATH", raising=False)
        temp = MagicMock()
        temp.name = str(tmp_path / "session")
        fake_hti = MagicMock()
        fake_hti.browser._subprocess_run_kwargs = {}
        with (
            patch.object(htmlmod.tempfile, "TemporaryDirectory", return_value=temp),
            patch.object(htmlmod, "_discover_chrome_executable", return_value="/chrome"),
            patch.object(htmlmod, "_Html2Image", return_value=fake_hti) as ctor,
        ):
            session = HTMLRenderer._create_chrome_session(trusted=False)
        kwargs = ctor.call_args.kwargs
        output_dir = htmlmod.os.path.join(temp.name, "output")
        input_dir = htmlmod.os.path.join(temp.name, "input")
        profile_dir = htmlmod.os.path.join(temp.name, "profile")
        crash_dir = htmlmod.os.path.join(temp.name, "crash")
        assert kwargs["output_path"] == output_dir
        assert kwargs["temp_path"] == input_dir
        assert f"--user-data-dir={profile_dir}" in kwargs["custom_flags"]
        assert f"--crash-dumps-dir={crash_dir}" in kwargs["custom_flags"]
        assert fake_hti.browser._subprocess_run_kwargs["timeout"] == _CHROME_TIMEOUT
        assert fake_hti.browser.use_new_headless is True
        assert session.output_path == output_dir
        assert session.input_path == input_dir
        session.cleanup()
        temp.cleanup.assert_called_once()

    def test_constructor_failure_cleans_profile(self, tmp_path):
        temp = MagicMock()
        temp.name = str(tmp_path / "failed")
        with (
            patch.object(htmlmod.tempfile, "TemporaryDirectory", return_value=temp),
            patch.object(htmlmod, "_discover_chrome_executable", return_value="/chrome"),
            patch.object(htmlmod, "_Html2Image", side_effect=RuntimeError("boom")),
            pytest.raises(RuntimeError, match="boom"),
        ):
            HTMLRenderer._create_chrome_session(trusted=False)
        temp.cleanup.assert_called_once()

    def test_headless_shell_uses_plain_headless_mode(self):
        fake_hti = MagicMock()
        fake_hti.browser._subprocess_run_kwargs = {}
        with (
            patch.object(
                htmlmod,
                "_discover_chrome_executable",
                return_value="/opt/chrome-headless-shell",
            ),
            patch.object(htmlmod, "_Html2Image", return_value=fake_hti),
        ):
            session = HTMLRenderer._create_chrome_session(trusted=False)
        try:
            assert fake_hti.browser.use_new_headless is None
        finally:
            session.cleanup()

    def test_each_render_gets_a_distinct_temporary_session(self, tmp_path):
        fake_a = MagicMock()
        fake_a.browser._subprocess_run_kwargs = {}
        fake_b = MagicMock()
        fake_b.browser._subprocess_run_kwargs = {}
        with (
            patch.object(htmlmod, "_discover_chrome_executable", return_value="/chrome"),
            patch.object(htmlmod, "_Html2Image", side_effect=[fake_a, fake_b]),
        ):
            first = HTMLRenderer._create_chrome_session(trusted=False)
            second = HTMLRenderer._create_chrome_session(trusted=False)
        try:
            assert first.output_path != second.output_path
        finally:
            first.cleanup()
            second.cleanup()


class TestResolveChromeExecutable:
    def test_prefers_dpg_chrome_bin(self, tmp_path, monkeypatch):
        chrome = tmp_path / "dpg-chrome"
        chrome.write_bytes(b"")
        other = tmp_path / "other-chrome"
        other.write_bytes(b"")
        monkeypatch.setenv("DPG_CHROME_BIN", str(chrome))
        monkeypatch.setenv("CHROME_BIN", str(other))
        assert _resolve_chrome_executable() == str(chrome)

    def test_missing_path_is_ignored(self, monkeypatch):
        monkeypatch.setenv("DPG_CHROME_BIN", "/no/such/chrome-binary")
        monkeypatch.delenv("CHROME_BIN", raising=False)
        monkeypatch.delenv("CHROME_PATH", raising=False)
        assert _resolve_chrome_executable() is None

    def test_headless_shell_matches_basename(self):
        assert _is_headless_shell("/opt/chrome-headless-shell") is True
        assert _is_headless_shell("/opt/hostedtoolcache/chrome") is False
        assert _is_headless_shell(None) is False

    def test_posix_validation_probe_has_a_timeout(self):
        completed = MagicMock(returncode=0, stdout=b"Chromium 123")
        with (
            patch.object(htmlmod.os, "name", "posix"),
            patch.object(htmlmod.shutil, "which", return_value="/usr/bin/chromium"),
            patch.object(htmlmod.subprocess, "run", return_value=completed) as run,
        ):
            assert htmlmod._validate_chrome_executable("chromium") == "/usr/bin/chromium"
        assert run.call_args.kwargs["timeout"] == htmlmod._CHROME_PROBE_TIMEOUT


class TestSafeHtmlPreparation:
    @pytest.mark.parametrize(
        "payload, forbidden",
        [
            ('<img src="file:///C:/secret.png">', "file:"),
            ('<img src="f&#105;le:///C:/secret.png">', "file:"),
            ('<img/src="file:///C:/secret.png">', "file:"),
            ('<img src="fi\tle:///C:/secret.png">', "fi\tle:"),
            ('<img src="./secret.png">', 'src="./secret.png"'),
            ('<img src="//host/share/secret.png">', "//host/share"),
            ('<img srcset="data:image/png;base64,AA== 1x, file:///C:/secret.png 2x">', "srcset="),
            ('<iframe srcdoc="<script>x()</script>"></iframe>', "<iframe"),
            ('<object data="file:///etc/passwd"></object>', "<object"),
            ('<div style="background:url(https://example.test/x)">x</div>', "style="),
            ('<table background="//host/share/x.png"><tr><td>x</td></tr></table>', "background="),
            ('<svg><image xlink:href="file:///C:/secret.png"></image></svg>', "xlink:href"),
            ('<form action="https://example.test"><input></form>', "<form"),
            ('<a href="https://example.test">link</a>', "href="),
            ('<img src=x onerror="alert(1)">', "onerror"),
            ('<base href="file:///C:/"><meta http-equiv="refresh" content="0;url=//host/">', "<base"),
        ],
    )
    def test_vectors_cannot_load_or_execute(self, payload, forbidden):
        out = _prepare_safe_document(payload)
        assert forbidden not in out.lower()
        assert "script-src 'none'" in out
        assert "default-src 'none'" in out

    def test_csp_precedes_body_and_author_meta_is_removed(self):
        out = _prepare_safe_document('<meta http-equiv="Content-Security-Policy" content="default-src *"><p>ok</p>')
        assert out.index("Content-Security-Policy") < out.index("<body>")
        assert out.lower().count("content-security-policy") == 1
        assert "default-src *" not in out

    def test_only_verified_embedded_raster_images_are_kept(self):
        allowed = "data:image/png;base64,iVBORw0KGgo="
        out = _prepare_safe_document(f'<img src="{allowed}"><img src="data:image/svg+xml;base64,PHN2Zz4=">')
        assert allowed in out
        assert "svg+xml" not in out

    def test_huge_data_image_is_stripped(self):
        huge = "data:image/png;base64," + ("A" * 3_000_000)
        out = _prepare_safe_document(f'<img src="{huge}">')
        assert "data:image/png" not in out

    def test_event_handlers_scripts_and_author_css_are_removed(self):
        out = _prepare_safe_document(
            '<script>alert(1)</script><style>body{background:url(//x)}</style><p onclick="alert(2)">safe text</p>'
        )
        assert "<script" not in out.lower()
        assert "<style>body{" not in out.lower()
        assert "onclick" not in out.lower()
        assert "safe text" in out

    def test_css_import_is_only_inert_text_in_body(self):
        out = _prepare_safe_document("<style>@import url(//example.test/x.css)</style>")
        body = out.split("<body>", 1)[1]
        assert "<style" not in body.lower()

    def test_controlled_css_and_wrapper_are_preserved(self):
        out = _prepare_safe_document("<h1>Title</h1>", css=".md-wrapper{padding:7px}", wrapper_class="md-wrapper")
        assert ".md-wrapper{padding:7px}" in out
        assert '<div class="md-wrapper"><h1>Title</h1></div>' in out

    def test_trusted_helpers_preserve_raw_behavior(self):
        raw = '<HTML><HEAD></HEAD><BODY><script>window.ran=true</script><img src="file:///C:/secret.png"></BODY></HTML>'
        out = _inject_helpers(raw)
        assert "window.ran=true" in out
        assert "file:///C:/secret.png" in out
        assert "scrollWidth" in out
        assert out.lower().index("<style>") < out.lower().index("</head>")


def _stock_bleach_clean(text):
    bleach = pytest.importorskip("bleach")
    return bleach.clean(
        text,
        tags=htmlmod._SAFE_HTML_TAGS,
        attributes=htmlmod._allow_safe_attribute,
        protocols=frozenset({"data"}),
        strip=True,
        strip_comments=True,
    )


def _tag_soup(rng, length):
    tags = [*sorted(htmlmod._SAFE_HTML_TAGS), "a", "font", "script", "section", "style", "svg", "title", "x"]
    attrs = ["", " id=a", ' class="c"', " title='t>t'", ' onclick="x()"', " colspan=2"]
    text = ["", "x", " ", "a b", "&amp;", "&lt;", "&#261;", "<", " & ", "\n", "zażółć"]
    parts = []
    for _ in range(length):
        roll = rng.random()
        if roll < 0.45:
            parts.append(f"<{rng.choice(tags)}{rng.choice(attrs)}>")
        elif roll < 0.75:
            parts.append(f"</{rng.choice(tags)}>")
        elif roll < 0.8:
            parts.append(rng.choice(["<!-- c -->", "<!doctype html>", "<?pi?>", "<br/>", "<p/>"]))
        else:
            parts.append(rng.choice(text))
    return "".join(parts)


class TestSanitizerCostLimits:
    """html5lib (inside bleach) is quadratic on nesting, re-opened formatting
    elements, fragmented text and misplaced table content (audit B-1); the
    sanitizer stops at named limits instead of hanging the preview worker."""

    @staticmethod
    def _rejected_quickly(html_text):
        start = time.perf_counter()
        prepared = htmlmod.prepare_html_string(html_text)
        elapsed = time.perf_counter() - start
        assert prepared.content is None
        assert prepared.error == "Content too complex for preview"
        assert elapsed < 1.0, f"rejection took {elapsed:.2f}s"

    def test_deeply_nested_divs_are_rejected_quickly(self):
        self._rejected_quickly("<div>" * 4000 + "x")

    def test_unclosed_formatting_tags_are_rejected(self):
        self._rejected_quickly("<b>" * 5000 + "x")
        self._rejected_quickly("".join(f"<i title={i}>t" for i in range(5000)))

    def test_reopened_formatting_elements_are_rejected(self):
        # Every <p> re-creates all <b> still open: 2000 tags, millions of elements.
        self._rejected_quickly("".join(f"<p><b id={i}>x" for i in range(2000)))

    def test_counts_are_checked_before_parsing(self):
        with patch.object(htmlmod, "_metered_cleaner") as cleaner:
            for text in ("<i>" * (htmlmod._MAX_HTML_TAGS + 1), "&amp;" * (htmlmod._MAX_HTML_CHAR_REFS + 1)):
                with pytest.raises(htmlmod._HtmlTooComplex):
                    htmlmod._sanitize_html_fragment(text)
        cleaner.assert_not_called()

    def test_element_limit_counts_elements_html5lib_creates(self, monkeypatch):
        monkeypatch.setattr(htmlmod, "_MAX_HTML_ELEMENTS", 50)
        htmlmod._sanitize_html_fragment("<p>x</p>" * 40)
        with pytest.raises(htmlmod._HtmlTooComplex, match="elements"):
            htmlmod._sanitize_html_fragment("<p>x</p>" * 60)

    def test_fragmented_text_is_rejected(self, monkeypatch):
        monkeypatch.setattr(htmlmod, "_MAX_HTML_TEXT_COPY", 100_000)
        htmlmod._sanitize_html_fragment("x" * 10_000 + "&amp;" * 3)  # ~6 appends of 10 KB
        with pytest.raises(htmlmod._HtmlTooComplex, match="text"):
            htmlmod._sanitize_html_fragment("x" * 10_000 + "&amp;" * 20)

    def test_content_misplaced_in_tables_is_metered(self, monkeypatch):
        monkeypatch.setattr(htmlmod, "_MAX_HTML_SIBLING_SCAN", 1_000)
        htmlmod._sanitize_html_fragment("<table>" + "<br>" * 20)
        with pytest.raises(htmlmod._HtmlTooComplex, match="tables"):
            htmlmod._sanitize_html_fragment("<table>" + "<br>" * 100)

    def test_text_placed_before_a_table_is_metered(self, monkeypatch):
        monkeypatch.setattr(htmlmod, "_MAX_HTML_SIBLING_SCAN", 5)
        element = htmlmod._metered_cleaner().parser.tree.elementClass
        parent = element("div")
        children = [element("br") for _ in range(10)]
        for child in children:
            parent.appendChild(child)
        parent.insertText("x")  # appending after the last child scans nothing
        with pytest.raises(htmlmod._HtmlTooComplex, match="tables"):
            parent.insertText("x", insertBefore=children[5])

    def test_raw_file_reports_too_complex_without_logging_an_error(self, tmp_path, caplog):
        page = tmp_path / "deep.html"
        page.write_text("<div>" * 4000, encoding="utf-8")
        with caplog.at_level("ERROR", logger=htmlmod.__name__):
            prepared = htmlmod.prepare_html_file(str(page))
        assert prepared.content is None
        assert prepared.error == "File too complex for preview"
        assert not caplog.records

    def test_trusted_mode_does_not_run_the_sanitizer(self, tmp_path):
        page = tmp_path / "deep.html"
        page.write_text("<div>" * 4000, encoding="utf-8")
        prepared = htmlmod.prepare_html_file(str(page), trusted=True)
        assert prepared.error == ""
        assert prepared.content is not None

    def test_large_typical_documents_pass(self):
        body = "".join(
            f"<h2>Section {i}</h2><p>Some <strong>bold</strong>, <em>italic</em> and <code>a &lt; b</code>.</p>"
            f"<ul><li>one</li><li>two <b>x</b></li></ul>"
            for i in range(600)
        )
        table = "<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody>"
        table += "<tr><td>1</td><td><b>2</b></td></tr>" * 300 + "</tbody></table>"
        legacy = "<p>Old style<p>paragraphs<li>items<li>without end tags" * 200
        for text in (body, table, legacy):
            prepared = htmlmod.prepare_html_string(text)
            assert prepared.error == "", text[:40]

    def test_sanitizer_output_matches_stock_bleach(self):
        rng = random.Random(20261220)
        corpus = [
            "<p>hello <b>world</b></p>",
            "<b><p>x</b>y</p>" * 50,
            "<a><div>x</a>" * 50,
            "<table>" + "<span>x</span>" * 30,
            "<table><tr><td>a<td><b>b</b>" * 20,
            "<ul><li>a<li>b<ul><li>c</ul></ul>",
            "<pre>\nkeep\n</pre>",
            "<p><b id=1>x<p><b id=2>x<p>y",
            "<table>" + "x<x>" * 50,
            "<!-->a<!--->b<!-- -- -->c",
            '<img src=x onerror="alert(1)"><img src="data:image/png;base64,iVBORw0KGgo=">',
            "<script>alert(1)</script><style>p{}</style><p onclick=x>t</p>",
        ]
        corpus += [_tag_soup(rng, rng.randint(1, 200)) for _ in range(300)]
        for text in corpus:
            assert htmlmod._sanitize_html_fragment(text) == _stock_bleach_clean(text), text[:120]

    def test_linear_walker_is_used_and_cached(self):
        assert htmlmod._metered_cleaner().walker is htmlmod._linear_tree_walker()


class TestOpenPolicyAndLimits:
    def test_open_defaults_to_safe_mode(self, tmp_path):
        page = tmp_path / "page.html"
        page.write_text('<script>x()</script><img src="./local.png">', encoding="utf-8")
        renderer = HTMLRenderer("test")
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render"):
            assert renderer.open(str(page), 100, 100)
        assert renderer._trusted is False
        assert "Content-Security-Policy" in renderer._html_content
        assert "<script" not in renderer._html_content
        assert "./local.png" not in renderer._html_content
        assert "scrollWidth" not in renderer._html_content

    def test_open_trusted_is_explicit_and_preserves_raw_html(self, tmp_path):
        page = tmp_path / "page.html"
        page.write_text('<script>x()</script><img src="./local.png">', encoding="utf-8")
        renderer = HTMLRenderer("test")
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render"):
            assert renderer.open(str(page), 100, 100, trusted=True)
        assert renderer._trusted is True
        assert "<script>x()</script>" in renderer._html_content
        assert "./local.png" in renderer._html_content
        assert "<base href=" in renderer._html_content
        assert "scrollWidth" in renderer._html_content

    def test_open_string_is_always_safe(self):
        renderer = HTMLRenderer("test")
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render"):
            assert renderer.open_string(
                '<script>x()</script><p onclick="x()">hello</p>',
                100,
                100,
                css=".md-wrapper{padding:1px}",
                wrapper_class="md-wrapper",
            )
        assert renderer._trusted is False
        assert "<script" not in renderer._html_content
        assert "onclick" not in renderer._html_content
        assert ".md-wrapper{padding:1px}" in renderer._html_content
        assert "scrollWidth" not in renderer._html_content

    def test_open_string_rejects_oversized(self):
        big = "x" * (htmlmod._MAX_HTML_BYTES + 10)
        renderer = HTMLRenderer("test")
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render") as start:
            assert renderer.open_string(big, 100, 100) is False
        start.assert_not_called()
        assert "large" in renderer.status_text.lower()


class TestPreparedHtml:
    """The worker-side half of HTML preview: read + sanitize, no DPG."""

    def test_prepare_file_is_safe_by_default(self, tmp_path):
        page = tmp_path / "page.html"
        page.write_text("<script>x()</script><p>hi</p>", encoding="utf-8")
        prepared = htmlmod.prepare_html_file(str(page))
        assert prepared.content is not None and prepared.error == ""
        assert prepared.path == str(page)
        assert prepared.trusted is False
        assert "<script" not in prepared.content

    def test_prepare_file_reports_missing_and_oversized(self, tmp_path):
        assert htmlmod.prepare_html_file(str(tmp_path / "nope.html")).error == "Cannot read file"
        big = tmp_path / "big.html"
        big.write_bytes(b"x" * (htmlmod._MAX_HTML_BYTES + 1))
        prepared = htmlmod.prepare_html_file(str(big))
        assert prepared.content is None
        assert prepared.error == "File too large for preview"

    def test_prepare_string_rejects_oversized(self):
        prepared = htmlmod.prepare_html_string("x" * (htmlmod._MAX_HTML_BYTES + 10))
        assert prepared.content is None
        assert prepared.error == "Content too large for preview"

    def test_prepare_does_not_touch_dpg(self, tmp_path, mock_html_dpg):
        page = tmp_path / "page.html"
        page.write_text("<p>hi</p>", encoding="utf-8")
        mock_html_dpg.reset_mock()
        htmlmod.prepare_html_file(str(page), trusted=True)
        htmlmod.prepare_html_string("<p>hi</p>", wrapper_class="md-wrapper")
        assert mock_html_dpg.mock_calls == []

    def test_open_prepared_failure_shows_the_reason(self):
        renderer = HTMLRenderer("test")
        failed = htmlmod.PreparedHTML(None, error="Cannot read file")
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render") as start:
            assert renderer.open_prepared(failed, 100, 100) is False
        start.assert_not_called()
        assert renderer.status_text == "Cannot read file"

    def test_open_prepared_starts_the_render(self):
        renderer = HTMLRenderer("test")
        prepared = htmlmod.PreparedHTML("<p>x</p>", path="a.html", trusted=True)
        done = MagicMock()
        with patch.object(renderer, "_recreate_texture"), patch.object(renderer, "_start_render") as start:
            assert renderer.open_prepared(prepared, 100, 100, on_complete=done)
        start.assert_called_once()
        assert renderer._html_content == "<p>x</p>"
        assert renderer._trusted is True


class TestRenderQualityHelpers:
    def test_auto_trim_reduces_a_truly_blank_document(self):
        image = pytest.importorskip("PIL.Image")
        img = image.new("RGBA", (20, 20), _BG_COLOR_RGBA)
        trimmed = _auto_trim(img)
        try:
            assert trimmed.size == (20, 1)
        finally:
            img.close()
            trimmed.close()

    def test_auto_trim_keeps_low_contrast_dark_content(self):
        image = pytest.importorskip("PIL.Image")
        img = image.new("RGBA", (20, 30), _BG_COLOR_RGBA)
        img.putpixel((10, 20), (27, 26, 26, 255))
        trimmed = _auto_trim(img)
        try:
            assert 1 < trimmed.height < 30
            assert trimmed.getpixel((10, 2))[:3] == (27, 26, 26)
        finally:
            img.close()
            trimmed.close()

    def test_auto_trim_keeps_sparse_content_row(self):
        image = pytest.importorskip("PIL.Image")
        img = image.new("RGBA", (20, 30), _BG_COLOR_RGBA)
        img.putpixel((10, 20), (255, 255, 255, 255))
        trimmed = _auto_trim(img)
        try:
            assert 1 < trimmed.height < 30
            assert trimmed.getpixel((10, 2))[:3] == (255, 255, 255)
        finally:
            img.close()
            trimmed.close()

    def test_marker_requires_signature_and_decodes_both_dimensions(self):
        np = pytest.importorskip("numpy")
        pixels = np.zeros((10, 10, 4), dtype=np.uint8)
        width, height = 1234, 5678
        pixels[3, 3, :3] = (width >> 8, width & 255, 255)
        pixels[4, 3, :3] = (height >> 8, height & 255, 255)
        assert _read_overflow_marker(pixels) == (False, 0, 0)
        pixels[3, 4, :3] = (17, 34, 51)
        assert _read_overflow_marker(pixels) == (True, width, height)

    def test_clear_marker_changes_only_top_left_ten_pixels(self):
        np = pytest.importorskip("numpy")
        pixels = np.zeros((15, 15, 4), dtype=np.uint8)
        pixels[:10, :10] = 9
        pixels[:10, 10] = 7
        before_outside = pixels[10:].copy()
        _clear_marker(pixels)
        assert np.all(pixels[:10, :10] == 7)
        assert np.array_equal(pixels[10:], before_outside)

    def test_safe_clipping_heuristic_uses_bottom_rows(self):
        np = pytest.importorskip("numpy")
        pixels = np.empty((20, 10, 4), dtype=np.uint8)
        pixels[:] = _BG_COLOR_RGBA
        assert _looks_vertically_clipped(pixels) is False
        pixels[-1, 2] = (255, 255, 255, 255)
        assert _looks_vertically_clipped(pixels) is True

    def test_texture_status_reports_vertical_clipping(self):
        np = pytest.importorskip("numpy")
        renderer = HTMLRenderer("test")
        renderer._doc_array = np.zeros((1, 1, 4), dtype=np.uint8)
        renderer._doc_w = 1
        renderer._doc_h = 1
        renderer._tex_w = 21
        renderer._tex_h = 1
        renderer._viewport_buf = np.zeros((1, 21, 4), dtype=np.float32)
        renderer._buf_ptr = 1
        renderer._vertically_clipped = True
        with patch.object(htmlmod.ctypes, "memmove"):
            renderer._update_texture()
        assert f"Clipped at {htmlmod._RENDER_H}px" in renderer.status_text


class TestMainThreadHandoff:
    def test_start_render_arms_poll_before_submitting(self):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        old = MagicMock()
        renderer._render_future = old
        events = []
        future = MagicMock()
        with (
            patch.object(renderer, "_arm_poll", side_effect=lambda: events.append("poll")),
            patch.object(
                htmlmod.JobManager,
                "submit",
                side_effect=lambda *_args: events.append("submit") or future,
            ),
        ):
            renderer._start_render(100)
        old.cancel.assert_called_once()
        assert events == ["poll", "submit"]
        assert renderer._render_future is future

    def test_render_worker_skips_stale_generation_without_state_mutation(self):
        renderer = HTMLRenderer("test")
        renderer._render_generation = 5
        renderer._is_rendering = True
        with patch.object(renderer, "_create_chrome_session") as create:
            renderer._render_worker(100, 4, "<p>x</p>", False)
        create.assert_not_called()
        assert renderer._is_rendering is True

    def test_worker_success_queues_result_without_touching_dpg(self, mock_html_dpg, tmp_path):
        image = pytest.importorskip("PIL.Image")
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_generation = 1
        renderer._is_rendering = True
        session = _fake_session(tmp_path)
        screenshot = image.new("RGBA", (100, 30), _BG_COLOR_RGBA)
        screenshot.putpixel((10, 10), (255, 255, 255, 255))
        mock_html_dpg.reset_mock()
        with (
            patch.object(renderer, "_create_chrome_session", return_value=session),
            patch.object(renderer, "_hti_screenshot", return_value=screenshot),
        ):
            renderer._render_worker(100, 1, renderer._html_content, False)
        assert renderer._pending_render is not None
        assert renderer._pending_render.error is None
        assert renderer._is_rendering is True
        assert mock_html_dpg.mock_calls == []
        session.cleanup.assert_called_once()

    def test_worker_failure_becomes_polled_failure(self, mock_html_dpg):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_generation = 1
        renderer._is_rendering = True
        callback = MagicMock()
        renderer._on_complete = callback
        mock_html_dpg.reset_mock()
        with patch.object(renderer, "_create_chrome_session", side_effect=RuntimeError("boom")):
            renderer._render_worker(100, 1, renderer._html_content, False)
        assert renderer._pending_render is not None
        assert renderer._pending_render.error == "Render failed"
        assert renderer.status_text != "Render failed"
        assert mock_html_dpg.mock_calls == []
        renderer._apply_pending()
        assert renderer.is_rendering is False
        assert renderer.status_text == "Render failed"
        callback.assert_called_once()

    def test_cancelled_worker_is_silent(self):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_generation = 1
        with patch.object(renderer, "_create_chrome_session", side_effect=_ChromeCancelled):
            renderer._render_worker(100, 1, renderer._html_content, False)
        assert renderer._pending_render is None

    def test_stale_pending_result_does_not_invoke_callback(self):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_generation = 2
        callback = MagicMock()
        renderer._on_complete = callback
        renderer._pending_render = _PendingRender(1, None, 0, 0, None, 0, 0, 0, 0.0, False, "old")
        renderer._apply_pending()
        callback.assert_not_called()

    def test_frame_poll_applies_pending_result_under_dpg_mutex(self, mock_html_dpg):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_generation = 1
        renderer._is_rendering = True
        renderer._pending_render = _PendingRender(1, None, 0, 0, None, 0, 0, 0, 0.0, False, "failed")
        HTMLRenderer._poll_targets.append(renderer)

        HTMLRenderer._poll_frame()

        mock_html_dpg.mutex.assert_called_once()
        assert renderer.status_text == "failed"
        assert renderer.is_rendering is False

    def test_resize_worker_queues_without_dpg_then_poll_applies(self, mock_html_dpg):
        np = pytest.importorskip("numpy")
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._full_array = np.zeros((20, 20, 4), dtype=np.uint8)
        renderer._full_w = 20
        renderer._full_h = 20
        renderer._tex_w = 100
        renderer._tex_h = 100
        callback = MagicMock()
        renderer._on_resize_complete = callback
        scheduled = {}

        def schedule(_delay, fn):
            scheduled["fn"] = fn
            return MagicMock()

        with patch.object(htmlmod.JobManager, "schedule_timer", side_effect=schedule):
            renderer.on_resize(200, 150)
        mock_html_dpg.reset_mock()
        scheduled["fn"]()
        assert renderer._pending_resize is not None
        assert mock_html_dpg.mock_calls == []
        with (
            patch.object(renderer, "_recreate_texture") as recreate,
            patch.object(renderer, "_start_render") as start,
            patch.object(HTMLRenderer, "_kill_owned_chrome"),
        ):
            renderer._apply_pending()
        recreate.assert_called_once_with(200, 150)
        start.assert_called_once_with(180)
        callback.assert_called_once()

    def test_close_clears_pending_unregisters_poll_and_cancels_work(self):
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._render_future = MagicMock()
        renderer._resize_timer = MagicMock()
        renderer._pending_render = _PendingRender(0, None, 0, 0, None, 0, 0, 0, 0.0, False, "old")
        HTMLRenderer._poll_targets.append(renderer)
        future = renderer._render_future
        timer = renderer._resize_timer
        with (
            patch.object(htmlmod.JobManager, "cancel_timer") as cancel_timer,
            patch.object(HTMLRenderer, "_kill_owned_chrome"),
        ):
            renderer.close()
        future.cancel.assert_called_once()
        cancel_timer.assert_called_once_with(timer)
        assert renderer._pending_render is None
        assert renderer not in HTMLRenderer._poll_targets
        assert not renderer.is_open

    def test_two_renderers_keep_results_and_sessions_independent(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        first = HTMLRenderer("first")
        second = HTMLRenderer("second")
        first._html_content = "<p>one</p>"
        second._html_content = "<p>two</p>"
        first._render_generation = second._render_generation = 1
        sessions = [_fake_session(tmp_path / "one"), _fake_session(tmp_path / "two")]

        def screenshot(_session, _html, width, _height, _generation):
            return image.new("RGBA", (width, 20), _BG_COLOR_RGBA)

        with (
            patch.object(HTMLRenderer, "_create_chrome_session", side_effect=sessions),
            patch.object(HTMLRenderer, "_hti_screenshot", side_effect=screenshot),
        ):
            first._render_worker(100, 1, first._html_content, False)
            second._render_worker(120, 1, second._html_content, False)
        assert first._pending_render is not None
        assert second._pending_render is not None
        assert first._pending_render.doc_width == 100
        assert second._pending_render.doc_width == 120
        sessions[0].cleanup.assert_called_once()
        sessions[1].cleanup.assert_called_once()


class TestScreenshotOutput:
    def test_loads_the_page_verbatim_and_removes_both_files(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        renderer = HTMLRenderer("test")
        renderer._render_generation = 1
        session = _fake_session(tmp_path)
        loaded = {}

        def load_str(content, as_filename):
            (tmp_path / as_filename).write_bytes(content.encode("utf-8"))

        def screenshot_loaded_file(*, file, output_file, size):
            loaded["page"] = (tmp_path / file).read_bytes()
            loaded["size"] = size
            image.new("RGB", size, (255, 0, 0)).save(tmp_path / output_file)

        session.hti.load_str.side_effect = load_str
        session.hti.screenshot_loaded_file.side_effect = screenshot_loaded_file
        img = renderer._hti_screenshot(session, "<!doctype html><p>x</p>", 10, 12, 1)
        try:
            assert img.size == (10, 12)
        finally:
            img.close()
        assert loaded["page"] == b"\xef\xbb\xbf<!doctype html><p>x</p>"
        # No overscan: --hide-scrollbars leaves no strip to crop away.
        assert loaded["size"] == (10, 12)
        session.hti.screenshot.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_page_file_is_removed_when_chrome_fails(self, tmp_path):
        renderer = HTMLRenderer("test")
        renderer._render_generation = 1
        session = _fake_session(tmp_path)

        def load_str(content, as_filename):
            (tmp_path / as_filename).write_text(content, encoding="utf-8")

        session.hti.load_str.side_effect = load_str
        session.hti.screenshot_loaded_file.side_effect = RuntimeError("chrome crashed")
        with pytest.raises(RuntimeError, match="chrome crashed"):
            renderer._hti_screenshot(session, "<p>x</p>", 10, 10, 1)
        assert list(tmp_path.iterdir()) == []
        assert htmlmod._chrome_owner.renderer is None


class TestChromeLoadsTheDocumentAsWritten:
    """``Html2Image.screenshot(html_str=...)`` wrapped every page in its own
    template, which put the doctype and the safe-mode CSP inside ``<body>``:
    Chrome ignored the policy and rendered in quirks mode. These tests run the
    real html2image session code with only the browser launch replaced."""

    @pytest.fixture
    def real_session(self, monkeypatch, tmp_path):
        pytest.importorskip("html2image")
        chrome_mod = pytest.importorskip("html2image.browsers.chrome")
        image = pytest.importorskip("PIL.Image")
        monkeypatch.setattr(chrome_mod, "_find_chrome", lambda executable=None: executable or "/fake/chrome")
        monkeypatch.setattr(htmlmod, "_discover_chrome_executable", lambda: "/fake/chrome")
        sessions = []
        loads = []

        def make(*, trusted=False):
            session = HTMLRenderer._create_chrome_session(trusted=trusted)
            sessions.append(session)
            session.hti.screenshot = MagicMock(side_effect=AssertionError("html2image wrapper used"))

            def launch(*, input, output_path, output_file, size):  # noqa: A002 - html2image's name
                with open(input, "rb") as page:
                    loads.append((page.read(), size))
                image.new("RGB", size, _BG_COLOR_RGBA[:3]).save(os.path.join(output_path, output_file))

            session.hti.browser.screenshot = launch
            return session

        yield make, loads
        for session in sessions:
            session.cleanup()

    def _shoot(self, session, html_text, width=500, height=100):
        renderer = HTMLRenderer("test")
        renderer._render_generation = 1
        img = renderer._hti_screenshot(session, html_text, width, height, 1)
        img.close()

    def test_safe_page_starts_with_doctype_and_has_csp_in_head(self, real_session):
        make, loads = real_session
        session = make(trusted=False)
        doc = htmlmod.prepare_html_string("<p>hello</p>").content
        self._shoot(session, doc)

        raw, size = loads[-1]
        assert size == (500, 100)
        assert raw.startswith(b"\xef\xbb\xbf<!doctype html>")
        text = raw.decode("utf-8-sig")
        assert text == doc
        head = text.split("</head>", 1)[0]
        assert "<body" not in head
        assert f'<meta http-equiv="Content-Security-Policy" content="{htmlmod._SAFE_CSP}">' in head
        assert list(Path(session.input_path).iterdir()) == []

    def test_html5_parser_sees_the_csp_in_head_and_no_quirks_mode(self, real_session):
        html5lib = pytest.importorskip("bleach._vendor.html5lib")
        make, loads = real_session
        self._shoot(make(trusted=False), htmlmod.prepare_html_string("<p>hello</p>").content)
        parser = html5lib.HTMLParser(namespaceHTMLElements=False)
        tree = parser.parse(loads[-1][0].decode("utf-8-sig"))
        head = tree.find("head")
        policies = [meta.get("content") for meta in head.iter("meta") if meta.get("http-equiv")]
        assert policies == [htmlmod._SAFE_CSP]
        assert parser.compatMode == "no quirks"
        assert tree.find("body").find("meta") is None

    def test_trusted_page_is_loaded_verbatim(self, real_session, tmp_path):
        make, loads = real_session
        page = tmp_path / "page.html"
        page.write_text("<!doctype html><html><head></head><body><p>x</p></body></html>", encoding="utf-8")
        prepared = htmlmod.prepare_html_file(str(page), trusted=True)
        self._shoot(make(trusted=True), prepared.content)
        assert loads[-1][0] == b"\xef\xbb\xbf" + prepared.content.encode("utf-8")
        assert loads[-1][0].startswith(b"\xef\xbb\xbf<!doctype html><html><head><base href=")


class TestChromeProcessOwnership:
    def test_kill_process_tree_stops_child(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            htmlmod._kill_process_tree(proc)
            assert proc.poll() is not None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)

    def test_close_kills_owned_process(self):
        renderer = HTMLRenderer("test")
        proc = MagicMock()
        proc.poll.return_value = None
        proc.pid = 12345
        # Stub the create-time probe: a real psutil lookup of PID 12345 is
        # nondeterministic on CI (the PID may or may not exist).
        with patch.object(htmlmod, "_chrome_create_time", return_value=111.0):
            HTMLRenderer._register_chrome(proc, renderer)
        with patch.object(htmlmod, "_kill_process_tree") as kill:
            renderer.close()
        kill.assert_called_once_with(proc, 111.0)

    def test_close_does_not_kill_other_renderer_process(self):
        mine = HTMLRenderer("mine")
        other = HTMLRenderer("other")
        proc = MagicMock()
        proc.poll.return_value = None
        HTMLRenderer._register_chrome(proc, other)
        with patch.object(htmlmod, "_kill_process_tree") as kill:
            mine.close()
        kill.assert_not_called()

    def test_shutdown_shared_kills_all_and_resets_poll(self):
        proc = MagicMock()
        proc.poll.return_value = None
        renderer = HTMLRenderer("test")
        with patch.object(htmlmod, "_chrome_create_time", return_value=None):
            HTMLRenderer._register_chrome(proc, renderer)
        HTMLRenderer._poll_targets.append(renderer)
        HTMLRenderer._poll_armed = True
        htmlmod._chrome_available_cache = True
        with patch.object(htmlmod, "_kill_process_tree") as kill:
            HTMLRenderer.shutdown_shared()
        kill.assert_called_once_with(proc)
        assert HTMLRenderer._chrome_procs == []
        assert HTMLRenderer._poll_targets == []
        assert HTMLRenderer._poll_armed is False
        assert htmlmod._chrome_available_cache is None

    def test_popen_run_aborts_when_generation_changed(self):
        renderer = HTMLRenderer("test")
        renderer._render_generation = 2
        htmlmod._chrome_owner.renderer = renderer
        htmlmod._chrome_owner.generation = 1
        with patch.object(subprocess, "Popen") as popen, pytest.raises(_ChromeCancelled):
            _chrome_popen_run(["chrome"])
        popen.assert_not_called()

    def test_popen_run_kills_if_stale_after_spawn(self):
        renderer = HTMLRenderer("test")
        renderer._render_generation = 1
        proc = MagicMock()
        proc.poll.return_value = None
        proc.pid = 99
        proc.returncode = 1
        proc.communicate.return_value = (None, None)

        def popen(*_args, **_kwargs):
            renderer._render_generation = 2
            return proc

        htmlmod._chrome_owner.renderer = renderer
        htmlmod._chrome_owner.generation = 1
        with (
            patch.object(subprocess, "Popen", side_effect=popen),
            patch.object(htmlmod, "_kill_process_tree") as kill,
            pytest.raises(_ChromeCancelled),
        ):
            _chrome_popen_run(["chrome"])
        kill.assert_called_once_with(proc)
        assert HTMLRenderer._chrome_procs == []

    def test_popen_run_kills_on_timeout(self):
        proc = MagicMock()
        proc.poll.return_value = None
        proc.pid = 1
        proc.returncode = -9
        proc.communicate.side_effect = [
            subprocess.TimeoutExpired(cmd="chrome", timeout=0.01),
            (None, None),
        ]
        with (
            patch.object(subprocess, "Popen", return_value=proc),
            patch.object(htmlmod, "_kill_process_tree") as kill,
            pytest.raises(subprocess.TimeoutExpired),
        ):
            _chrome_popen_run(["chrome"], timeout=0.01)
        kill.assert_called_once_with(proc)

    @pytest.mark.skipif(
        not html_available(),
        reason="html2image backend not importable in this environment",
    )
    def test_chromium_run_hook_is_installed(self):
        with patch.object(htmlmod, "_chromium_run_patched", False):
            _ensure_chromium_run_hook()
            import html2image.browsers.chromium as chromium_mod

            assert isinstance(chromium_mod.subprocess, htmlmod._ChromiumSubprocessProxy)

    @pytest.mark.skipif(
        not html_available(),
        reason="html2image backend not importable in this environment",
    )
    def test_shutdown_shared_unpatches_html2image_hook(self):
        _ensure_chromium_run_hook()
        import html2image.browsers.chromium as chromium_mod

        assert isinstance(chromium_mod.subprocess, htmlmod._ChromiumSubprocessProxy)
        HTMLRenderer.shutdown_shared()
        assert htmlmod._chromium_run_patched is False
        assert not isinstance(chromium_mod.subprocess, htmlmod._ChromiumSubprocessProxy)
        _ensure_chromium_run_hook()

    def test_kill_process_tree_skips_reused_pid(self):
        proc = MagicMock()
        proc.poll.return_value = None
        proc.pid = 4242
        parent = MagicMock()
        parent.create_time.return_value = 100.0
        fake_psutil = MagicMock()
        fake_psutil.Process.return_value = parent
        with patch.object(htmlmod, "_psutil", fake_psutil):
            htmlmod._kill_process_tree(proc, 10.0)
        parent.kill.assert_not_called()
        proc.kill.assert_not_called()

    def test_retry_rmtree_retries_then_ignores(self, tmp_path, monkeypatch):
        target = tmp_path / "locked"
        target.mkdir()
        calls = {"n": 0}

        def boom(_path, ignore_errors=False):
            calls["n"] += 1
            if ignore_errors:
                return
            raise OSError("locked")

        monkeypatch.setattr(htmlmod.shutil, "rmtree", boom)
        monkeypatch.setattr(htmlmod.time, "sleep", lambda _seconds: None)
        htmlmod._retry_rmtree(str(target), attempts=2)
        assert calls["n"] == 3

    def test_env_helpers_clamp_and_reject_garbage(self, monkeypatch):
        monkeypatch.setenv("DPG_TEST_LIMIT", "99999")
        assert htmlmod._env_int("DPG_TEST_LIMIT", 10, minimum=1, maximum=20) == 20
        monkeypatch.setenv("DPG_TEST_LIMIT", "nope")
        assert htmlmod._env_int("DPG_TEST_LIMIT", 10, minimum=1, maximum=20) == 10
        monkeypatch.setenv("DPG_TEST_LIMIT", "0.05")
        assert htmlmod._env_float("DPG_TEST_LIMIT", 0.4, minimum=0.1, maximum=1.0) == 0.1
        monkeypatch.delenv("DPG_TEST_LIMIT", raising=False)
        assert htmlmod._env_int("DPG_TEST_LIMIT", 10, minimum=1, maximum=20) == 10


class TestKeepFirstScreenshot:
    def test_keeps_first_capture_when_wider_shot_fails(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._trusted = True
        renderer._render_generation = 1
        first = image.new("RGBA", (htmlmod._MIN_CHROME_W, 40), _BG_COLOR_RGBA)
        first.putpixel((3, 3), (3, 132, 255, 255))  # scroll_w = 900
        first.putpixel((4, 3), (17, 34, 51, 255))
        first.putpixel((3, 4), (0, 20, 255, 255))  # scroll_h = 20
        first.putpixel((20, 20), (255, 0, 0, 255))
        session = _fake_session(tmp_path)
        with (
            patch.object(renderer, "_create_chrome_session", return_value=session),
            patch.object(renderer, "_hti_screenshot", side_effect=[first, RuntimeError("second failed")]) as shot,
        ):
            renderer._render_worker(100, 1, renderer._html_content, True)
        assert [c.args[2] for c in shot.call_args_list] == [htmlmod._MIN_CHROME_W, 910]
        assert renderer._pending_render is not None
        assert renderer._pending_render.error is None
        assert renderer._pending_render.chrome_width == htmlmod._MIN_CHROME_W
        assert renderer._pending_render.doc_width == 100
        session.cleanup.assert_called_once()


class TestRenderWidth:
    """Full Chrome in ``--headless=new`` lays a page out at least ~500 px wide
    and cuts the screenshot at the window edge, so narrow panes lost the right
    part of every line (audit A-3). chrome-headless-shell on CI has no such
    minimum, so the width logic is tested here with a fake screenshot."""

    @staticmethod
    def _page_with_right_edge_ink(width, _height=40):
        image = pytest.importorskip("PIL.Image")
        img = image.new("RGBA", (width, 40), _BG_COLOR_RGBA)
        for x in range(width - 20, width):
            for y in range(10, 20):
                img.putpixel((x, y), (255, 255, 255, 255))
        return img

    def _render(self, tmp_path, content_w, *, trusted=False, shots=None):
        pytest.importorskip("numpy")
        renderer = HTMLRenderer("test")
        renderer._html_content = "<p>x</p>"
        renderer._trusted = trusted
        renderer._render_generation = 1
        side_effect = shots or (lambda _s, _h, width, height, _g: self._page_with_right_edge_ink(width, height))
        with (
            patch.object(renderer, "_create_chrome_session", return_value=_fake_session(tmp_path)),
            patch.object(renderer, "_hti_screenshot", side_effect=side_effect) as shot,
        ):
            renderer._render_worker(content_w, 1, renderer._html_content, trusted)
        assert renderer._pending_render is not None and renderer._pending_render.error is None
        return renderer._pending_render, [c.args[2] for c in shot.call_args_list]

    def test_min_width_is_500_and_fits_the_render_cap(self):
        assert htmlmod._MIN_CHROME_W <= htmlmod._MAX_RENDER_W
        assert min(500, htmlmod._MAX_RENDER_W) == htmlmod._MIN_CHROME_W

    @pytest.mark.parametrize("trusted", [False, True])
    def test_narrow_pane_renders_at_min_width_then_scales_down(self, tmp_path, trusted):
        np = pytest.importorskip("numpy")
        result, widths = self._render(tmp_path, 280, trusted=trusted)
        assert widths == [htmlmod._MIN_CHROME_W]
        assert result.chrome_width == htmlmod._MIN_CHROME_W
        assert result.full_width == htmlmod._MIN_CHROME_W
        assert result.doc_width == 280
        # The right edge of the page is still in the scaled document.
        ink = np.abs(result.doc_array.astype(int) - np.array(_BG_COLOR_RGBA)).max(axis=2) > 40
        columns = np.where(ink.any(axis=0))[0]
        assert columns.size and int(columns.max()) >= 278

    def test_wide_pane_renders_at_its_own_width(self, tmp_path):
        result, widths = self._render(tmp_path, 800)
        assert widths == [800]
        assert result.chrome_width == result.full_width == result.doc_width == 800

    def test_trusted_overflow_widens_beyond_the_min_width(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        first = image.new("RGBA", (htmlmod._MIN_CHROME_W, 40), _BG_COLOR_RGBA)
        first.putpixel((3, 3), (3, 132, 255, 255))  # scroll_w = 900
        first.putpixel((4, 3), (17, 34, 51, 255))
        first.putpixel((3, 4), (0, 20, 255, 255))  # scroll_h = 20
        second = self._page_with_right_edge_ink(910)
        result, widths = self._render(tmp_path, 280, trusted=True, shots=[first, second])
        assert widths == [htmlmod._MIN_CHROME_W, 910]
        assert result.chrome_width == result.full_width == 910
        assert result.doc_width == 280

    def test_overflow_marker_at_the_min_width_needs_no_second_shot(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        first = image.new("RGBA", (htmlmod._MIN_CHROME_W, 40), _BG_COLOR_RGBA)
        first.putpixel((3, 3), (1, 244, 255, 255))  # scroll_w = 500: fits the render
        first.putpixel((4, 3), (17, 34, 51, 255))
        first.putpixel((3, 4), (0, 20, 255, 255))
        first.putpixel((20, 20), (255, 0, 0, 255))
        result, widths = self._render(tmp_path, 280, trusted=True, shots=[first])
        assert widths == [htmlmod._MIN_CHROME_W]
        assert result.doc_width == 280

    def test_status_reports_the_scale_of_a_narrow_pane(self):
        np = pytest.importorskip("numpy")
        renderer = HTMLRenderer("test")
        renderer._doc_array = np.zeros((1, 280, 4), dtype=np.uint8)
        renderer._doc_w = 280
        renderer._doc_h = 1
        renderer._tex_w = 300
        renderer._tex_h = 1
        renderer._viewport_buf = np.zeros((1, 300, 4), dtype=np.float32)
        renderer._buf_ptr = 1
        renderer._last_chrome_w = htmlmod._MIN_CHROME_W
        with patch.object(htmlmod.ctypes, "memmove"):
            renderer._update_texture()
        assert "Scale: 56%" in renderer.status_text
