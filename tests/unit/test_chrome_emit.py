"""Unit tests for CSS Paged Media compiler, HTML emitter, ChromeBackend, and render CLI."""

from __future__ import annotations

import argparse
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import _support as _test_support  # noqa: F401

# isort: split

from hyperfocused.models import CalloutSpec, ExitCode, Finding, Severity
from hyperfocused.parse.ir import (
    ActivityBox,
    Alert,
    Booklet,
    CodeBlock,
    CodeSpan,
    Document,
    Emph,
    Figure,
    Heading,
    ImageInline,
    Link,
    ListBlock,
    ListItem,
    MathBlock,
    MathInline,
    MermaidBlock,
    Para,
    Strong,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.presets.schema import (
    EditorialSpec,
    EngineSpec,
    PageSpec,
    Preset,
    TypographySpec,
)
from hyperfocused.render import cmd as render_cmd
from hyperfocused.render.backend import RenderBackend, RenderOptions, RenderResult
from hyperfocused.render.chrome import (
    CSP_META_TAG,
    ChromeBackend,
    build_chrome_args,
    discover_chrome_binary,
    emit_html,
)
from hyperfocused.render.css import build_css, escape_css_str
from hyperfocused.svgsafe import SvgSafetyError


def _make_preset(
    *,
    slug: str = "test-preset",
    engine_default: str = "chrome",
    engine_enforce: str = "",
    pdf_standard: str = "ua-1",
    inner_gutter_mm: float = 0.0,
    outer_gutter_mm: float = 0.0,
    full_bleed_bg: bool = False,
    no_italics: bool = False,
    palette: dict[str, str] | None = None,
    callouts: list[CalloutSpec] | None = None,
) -> Preset:
    return Preset(
        schema_version=1,
        slug=slug,
        display_name="Test Preset",
        description="Synthetic preset for unit tests.",
        extends="",
        engine=EngineSpec(
            default=engine_default,
            enforce=engine_enforce,
            pdf_standard=pdf_standard,
        ),
        page=PageSpec(
            size="A4",
            margin_top_mm=18.0,
            margin_right_mm=16.0,
            margin_bottom_mm=18.0,
            margin_left_mm=16.0,
            inner_gutter_mm=inner_gutter_mm,
            outer_gutter_mm=outer_gutter_mm,
            full_bleed_bg=full_bleed_bg,
        ),
        typography=TypographySpec(),
        palette=palette
        or {
            "bg": "#F7F4EE",
            "ink": "#1A1A1A",
            "accent": "#1B4D7E",
            "code_bg": "#ECECEC",
            "code_ink": "#111111",
        },
        contrast=[],
        callouts=callouts or [],
        editorial=EditorialSpec(no_italics=no_italics),
    )


def _sample_alerts() -> list[CalloutSpec]:
    return [
        CalloutSpec(
            kind="WARNING",
            label="WARNING",
            fg="#111111",
            bg="#FFF4E5",
            border="#B45309",
            icon="triangle",
            safety_triangle=True,
            sticky=True,
            border_width_pt=3.0,
            badge_fg="#FFFFFF",
            badge_bg="#B45309",
        ),
        CalloutSpec(
            kind="NOTICE",
            label="NOTICE",
            fg="#111111",
            bg="#EFF6FF",
            border="#1D4ED8",
            icon="info",
            safety_triangle=False,
            sticky=False,
            border_width_pt=2.0,
            badge_fg="#FFFFFF",
            badge_bg="#1D4ED8",
        ),
    ]


class _FakeBackend:
    name = "fake"

    def __init__(self, engine_name: str = "chrome") -> None:
        self.engine_name = engine_name
        self.calls: list[tuple[object, Preset, Path, RenderOptions]] = []

    def is_available(self) -> tuple[bool, str]:
        return (True, f"/fake/{self.engine_name}")

    def render(
        self,
        target: Document | Booklet,
        preset: Preset,
        out_path: Path,
        opts: RenderOptions,
    ) -> RenderResult:
        self.calls.append((target, preset, out_path, opts))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"%PDF-1.4\n%fake\n")
        return RenderResult(
            out_path=out_path,
            engine=self.engine_name,
            pages=2,
            pdf_standard=opts.pdf_standard,
        )


def _render_args(**overrides: object) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    render_cmd.add_parser(sub)
    argv = ["render"]
    target = overrides.pop("target", None)
    if target is not None:
        argv.append(str(target))
    for key, val in overrides.items():
        flag = "--" + key.replace("_", "-")
        if isinstance(val, bool):
            if val:
                argv.append(flag)
        elif val is not None and val != "":
            argv.extend([flag, str(val)])
    return parser.parse_args(argv)


class TestCssEmitter(unittest.TestCase):
    def test_font_face_uri_encoding_with_spaces_and_font_synthesis_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fonts_dir = Path(td) / "my fonts" / "atkinson #1"
            fonts_dir.mkdir(parents=True)
            preset = _make_preset()
            css = build_css(preset, RenderOptions(), fonts_dir=fonts_dir)

            self.assertIn("Atkinson Hyperlegible Next", css)
            self.assertIn("Atkinson Hyperlegible Mono", css)
            self.assertIn("my%20fonts", css)
            self.assertIn("atkinson%20%231", css)
            self.assertIn("file://", css)
            self.assertNotIn("my fonts", css)
            self.assertIn("font-synthesis: none;", css)
            self.assertEqual(css.count("@font-face"), 6)
            # Mono has normal only (no italic @font-face for Mono)
            mono_blocks = [
                blk.split("}", 1)[0]
                for blk in css.split("@font-face")[1:]
                if "Atkinson Hyperlegible Mono" in blk.split("}", 1)[0]
            ]
            self.assertEqual(len(mono_blocks), 2)
            for blk in mono_blocks:
                self.assertIn("font-style: normal;", blk)
                self.assertNotIn("font-style: italic;", blk)

    def test_duplex_gutters_and_page_rules(self) -> None:
        preset = _make_preset(inner_gutter_mm=22.0, outer_gutter_mm=13.0)
        css = build_css(
            preset,
            RenderOptions(page_size="A4"),
            header_title='Title </style> "quoted"\nline\u2028sep',
        )
        self.assertIn("@page :left", css)
        self.assertIn("margin-left: 13mm;", css)
        self.assertIn("margin-right: 22mm;", css)
        self.assertIn("@page :right", css)
        self.assertIn("@page :first", css)
        self.assertIn("@page cover_page", css)
        self.assertNotIn("</style>", css)
        self.assertIn("\\3c /style\\3e ", css)
        self.assertIn("\\2028 ", css)
        self.assertIn('\\"quoted\\"', css)
        self.assertIn("\\a line", css)

    def test_escape_css_str_all_specials(self) -> None:
        raw = '<>"\\\n\r\u2028\u2029'
        escaped = escape_css_str(raw)
        self.assertEqual(
            escaped,
            '\\3c \\3e \\"\\\\\\a \\d \\2028 \\2029 ',
        )

    def test_medium_print_vs_screen_background(self) -> None:
        preset = _make_preset(full_bleed_bg=True, palette={"bg": "#EFE9DC", "ink": "#111111"})
        css_screen = build_css(preset, RenderOptions(medium="screen"))
        css_print = build_css(preset, RenderOptions(medium="print"))

        self.assertIn("background-color: #EFE9DC;", css_screen)
        self.assertNotIn("#EFE9DC", css_print)
        self.assertIn("background-color: #FFFFFF;", css_print)

    def test_no_italics_override_and_layout_invariants(self) -> None:
        preset = _make_preset(no_italics=True, callouts=_sample_alerts())
        css = build_css(preset, RenderOptions())
        self.assertIn("font-style: normal;\n  font-weight: 700;", css)
        self.assertIn("min-height: 296mm;", css)
        self.assertIn(".cover-title::before {\n  display: none !important;\n}", css)
        self.assertIn("align-items: stretch;", css)
        self.assertIn("border-top: 0.7pt solid currentColor;", css)
        self.assertIn("display: table-header-group;", css)
        self.assertIn("table-compact", css)
        self.assertIn("table-med", css)
        self.assertIn("table-wide", css)
        self.assertIn("table-xwide", css)
        self.assertIn(".table-short", css)
        self.assertIn("tabular-nums", css)
        self.assertIn("orphans: 3;", css)
        self.assertIn("widows: 3;", css)
        self.assertIn("break-after: avoid;", css)
        self.assertIn("print-color-adjust: exact !important;", css)
        self.assertIn("-webkit-print-color-adjust: exact !important;", css)
        self.assertIn(
            'font-family: "Atkinson Hyperlegible Next", "Noto Sans", "DejaVu Sans", '
            '"Liberation Sans", "Menlo", sans-serif;',
            css,
        )
        self.assertIn(
            'font-family: "Atkinson Hyperlegible Mono", "Menlo", "DejaVu Sans Mono", '
            '"Liberation Mono", monospace;',
            css,
        )
        task_idx = css.index("li.task-item {")
        task_block = css[task_idx : css.index("}", task_idx)]
        self.assertIn("display: flex;", task_block)
        self.assertIn("align-items: flex-start;", task_block)
        self.assertIn("break-inside: avoid;", task_block)
        self.assertIn(".task-body {", css)
        self.assertNotIn("☐", css)
        self.assertNotIn("☑", css)

    def test_text_align_sanitized_against_css_injection(self) -> None:
        preset = _make_preset()
        bad_preset = Preset(
            schema_version=preset.schema_version,
            slug=preset.slug,
            display_name=preset.display_name,
            description=preset.description,
            extends=preset.extends,
            engine=preset.engine,
            page=preset.page,
            typography=TypographySpec(align="left; } body { color: red"),
            palette=preset.palette,
            contrast=preset.contrast,
            callouts=preset.callouts,
            editorial=preset.editorial,
        )
        css = build_css(bad_preset, RenderOptions())
        self.assertNotIn("color: red", css)
        self.assertIn("text-align: left;", css)


class TestHtmlEmitter(unittest.TestCase):
    def test_csp_meta_and_xss_escaping(self) -> None:
        doc = Document(
            meta={"owner": '<script>alert(1)</script>'},
            title='Guide <img src=x onerror="evil()">',
            blocks=(
                Heading(
                    level=2,
                    inlines=(Text("<b>Heading</b>"),),
                    raw_text="<b>Heading</b>",
                ),
                Para(
                    inlines=(
                        Text('Plain <script>bad()</script> "q"'),
                        Strong((Text("bold"),)),
                        Emph((Text("em"),)),
                        CodeSpan("<svg onload=alert(1)>"),
                        Link(
                            href="javascript:alert(1)",
                            title='t"x',
                            inlines=(Text("JS"),),
                            kind="external",
                        ),
                        Link(
                            href="file:///etc/passwd",
                            title="",
                            inlines=(Text("Local File"),),
                            kind="file_uri",
                        ),
                        Link(
                            href="javascript:alert(1)",
                            title="",
                            inlines=(Text("FakeAnchor"),),
                            kind="anchor",
                        ),
                        MathInline(raw="x^2 < y", alt="x squared < y"),
                    )
                ),
                CodeBlock(lang="py", text="print('<tag>')"),
                ListBlock(
                    ordered=False,
                    start=1,
                    items=(
                        ListItem(checked=False, blocks=(Para((Text("todo"),)),)),
                        ListItem(checked=True, blocks=(Para((Text("done"),)),)),
                    ),
                ),
                Table(
                    headers=((Text("A"),), (Text("B"),)),
                    alignments=("left", "right"),
                    rows=(((Text("1"),), (Text("2"),)),),
                    size_class="compact",
                    is_short=True,
                ),
                MathBlock(raw="a/b > 0", alt="a over b > 0"),
                ThematicBreak(),
                ActivityBox(title="Try <this>", blocks=(Para((Text("step"),)),)),
            ),
        )
        out = emit_html(doc, _make_preset(), RenderOptions())
        self.assertIn(CSP_META_TAG, out)
        self.assertNotIn("<script>", out)
        self.assertNotIn('<img src=x onerror="evil()">', out)
        self.assertNotIn("javascript:alert(1)", out)
        self.assertNotIn("file:///etc/passwd", out)
        self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", out)
        self.assertIn("&lt;svg onload=alert(1)&gt;", out)
        self.assertIn('<span class="doc-ref">Local File</span>', out)
        self.assertIn('<span class="doc-ref">FakeAnchor</span>', out)
        self.assertIn("x^2 &lt; y", out)
        self.assertIn("a/b &gt; 0", out)
        self.assertIn('class="table-compact table-short"', out)
        self.assertIn("task-unchecked", out)
        self.assertIn("task-checked", out)
        self.assertIn('<div class="task-body"><p>todo</p></div>', out)
        self.assertIn('<div class="task-body"><p>done</p></div>', out)
        self.assertNotIn("☐", out)
        self.assertNotIn("☑", out)

    def test_ansi_z5356_triangle_vs_notice_iconless(self) -> None:
        doc = Document(
            meta={},
            title="Safety",
            blocks=(
                Alert(
                    kind="WARNING",
                    title_inlines=(Text("High Voltage"),),
                    blocks=(Para((Text("Shut off breaker."),)),),
                ),
                Alert(
                    kind="NOTICE",
                    title_inlines=(Text("Keep Dry"),),
                    blocks=(Para((Text("Store indoors."),)),),
                ),
            ),
        )
        out = emit_html(doc, _make_preset(), RenderOptions(), alerts=_sample_alerts())
        self.assertIn("callout-safety-triangle", out)
        self.assertIn("callout-warning", out)
        self.assertIn("callout-sticky", out)
        notice_start = out.index('<aside class="callout callout-notice"')
        notice_end = out.index("</aside>", notice_start)
        notice_chunk = out[notice_start:notice_end]
        self.assertNotIn("<svg", notice_chunk)
        self.assertNotIn("triangle", notice_chunk)

    def test_booklet_toc_dedup_and_internal_md_link_rewrite(self) -> None:
        ch1 = Document(
            meta={},
            title="01 — Getting Started",
            blocks=(
                Para(
                    (
                        Link(
                            href="./02-wiring.md",
                            title="",
                            inlines=(Text("Next"),),
                            kind="relative_md",
                        ),
                        Text(" "),
                        Link(
                            href="./missing.md",
                            title="",
                            inlines=(Text("Missing"),),
                            kind="relative_md",
                        ),
                    )
                ),
            ),
            source_path=Path("/project/guide/01-start.md"),
        )
        ch2 = Document(
            meta={},
            title="02: Wiring Details",
            blocks=(Para((Text("Details"),)),),
            source_path=Path("/project/guide/02-wiring.md"),
        )
        booklet = Booklet(
            title="Workshop Manual",
            subtitle="Rev A",
            meta={"author": "Docs Team"},
            intro_note="Intro text",
            chapters=(ch1, ch2),
        )
        out = emit_html(booklet, _make_preset(), RenderOptions())
        self.assertIn('<span class="toc-num">01</span><span class="toc-title">Getting Started</span>', out)
        self.assertIn('<span class="toc-num">02</span><span class="toc-title">Wiring Details</span>', out)
        self.assertNotIn("01 — Getting Started", out)
        self.assertNotIn("02: Wiring Details", out)
        self.assertIn('<a href="#chapter-2">Next</a>', out)
        self.assertIn('<span class="doc-ref">Missing</span>', out)

    def test_image_rejects_remote_file_and_symlink_and_sanitizes_svg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            secret = root / "secret.png"
            secret.write_bytes(b"\x89PNG\r\n\x1a\n")
            good_png = proj / "ok.png"
            good_png.write_bytes(b"\x89PNG\r\n\x1a\nOK")
            sym_png = proj / "link.png"
            os.symlink(secret, sym_png)
            sym_inside = proj / "link_inside.png"
            os.symlink(good_png, sym_inside)
            bad_svg = proj / "bad.svg"
            bad_svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><script>x()</script></svg>')
            good_svg = proj / "good.svg"
            good_svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><circle cx="5" cy="5" r="4"/></svg>')

            doc = Document(
                meta={},
                title="Images",
                blocks=(
                    Figure(src="https://example.com/a.png", alt="remote"),
                    Figure(src="http://example.com/b.png", alt="remote2"),
                    Figure(src="file:///etc/hosts", alt="rawfile"),
                    Figure(src="link.png", alt="symlink"),
                    Figure(src="link_inside.png", alt="syminside"),
                    Figure(src="ok.png", alt="goodpng"),
                    Figure(src="good.svg", alt="goodsvg"),
                    Para((ImageInline(src="https://example.com/in.png", alt="inremote"),)),
                    MermaidBlock(
                        diagram_id="d1",
                        raw="graph TD; A-->B;",
                        svg_bytes=b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>',
                    ),
                    MermaidBlock(diagram_id="d2", raw="graph LR; X-->Y;", svg_bytes=None),
                ),
                source_path=proj / "doc.md",
            )
            out = emit_html(doc, _make_preset(), RenderOptions(project_root=proj))
            self.assertNotIn("https://example.com", out)
            self.assertNotIn("http://example.com", out)
            self.assertNotIn("file:///etc/hosts", out)
            self.assertIn("data:image/png;base64,", out)
            self.assertIn("data:image/svg+xml;base64,", out)
            self.assertIn('<div class="mermaid-diagram"><svg', out)
            self.assertIn("graph LR; X--&gt;Y;", out)
            self.assertIn("[image omitted: symlink]", out)
            self.assertIn("[image omitted: syminside]", out)

            bad_doc = Document(
                meta={},
                title="Bad SVG",
                blocks=(Figure(src="bad.svg", alt="bad"),),
                source_path=proj / "doc.md",
            )
            with self.assertRaises(SvgSafetyError):
                emit_html(bad_doc, _make_preset(), RenderOptions(project_root=proj))

            bad_mermaid = Document(
                meta={},
                title="Bad Mermaid",
                blocks=(
                    MermaidBlock(
                        diagram_id="m",
                        raw="graph TD",
                        svg_bytes=b'<svg><script>alert(1)</script></svg>',
                    ),
                ),
            )
            with self.assertRaises(SvgSafetyError):
                emit_html(bad_mermaid, _make_preset(), RenderOptions())


class TestChromeBackend(unittest.TestCase):
    def test_chrome_backend_protocol_conformance(self) -> None:
        self.assertIsInstance(ChromeBackend(), RenderBackend)

    def test_discover_chrome_binary_cross_platform(self) -> None:
        self.assertEqual(
            discover_chrome_binary(
                env={"CHROME_BIN": "/opt/custom/chrome"},
                which_fn=lambda _n: None,
                exists_fn=lambda p: p == "/opt/custom/chrome",
                platform="linux",
            ),
            "/opt/custom/chrome",
        )
        self.assertEqual(
            discover_chrome_binary(
                env={},
                which_fn=lambda n: "/usr/bin/chrome" if n == "chrome" else None,
                exists_fn=lambda _p: False,
                platform="linux",
            ),
            "/usr/bin/chrome",
        )
        self.assertEqual(
            discover_chrome_binary(
                env={},
                which_fn=lambda _n: None,
                exists_fn=lambda p: p == "/Applications/Chromium.app/Contents/MacOS/Chromium",
                platform="darwin",
            ),
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        )
        self.assertIsNone(
            discover_chrome_binary(
                env={},
                which_fn=lambda _n: None,
                exists_fn=lambda p: p == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                platform="linux",
            )
        )
        self.assertEqual(
            discover_chrome_binary(
                env={},
                which_fn=lambda _n: None,
                exists_fn=lambda p: p == "/usr/bin/chromium-browser",
                platform="linux",
            ),
            "/usr/bin/chromium-browser",
        )
        self.assertEqual(
            discover_chrome_binary(
                env={"ProgramFiles": r"D:\Apps"},
                which_fn=lambda _n: None,
                exists_fn=lambda p: p == r"D:\Apps\Google\Chrome\Application\chrome.exe",
                platform="win32",
            ),
            r"D:\Apps\Google\Chrome\Application\chrome.exe",
        )

    def test_math_ast_lazy_emitter_hook(self) -> None:
        fake_latex = SimpleNamespace(ast_to_html=lambda node: '<span class="math-frac">ok</span>')
        doc = Document(
            meta={},
            title="Math",
            blocks=(MathBlock(raw="\\frac{1}{2}", ast=object(), alt="one half"),),  # type: ignore[arg-type]
        )
        with mock.patch("hyperfocused.render.chrome.importlib.import_module", return_value=fake_latex):
            out = emit_html(doc, _make_preset(), RenderOptions())
        self.assertIn('<span class="math-frac">ok</span>', out)
        self.assertIn('aria-label="one half"', out)

    def test_chrome_args_no_sandbox_default_off_and_env_opt_in(self) -> None:
        html_file = Path("/tmp/hf test/doc.html")
        profile_dir = Path("/tmp/hf test/profile")
        out_pdf = Path("/tmp/hf test/out.pdf")
        opts = RenderOptions(generate_outlines=True)

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HYPERFOCUSED_CHROME_NO_SANDBOX", None)
            args = build_chrome_args("/bin/chrome", html_file, profile_dir, out_pdf, opts)
        self.assertNotIn("--no-sandbox", args)
        self.assertIn("--headless=new", args)
        self.assertIn("--generate-pdf-document-outline", args)
        self.assertIn("--disable-extensions", args)
        self.assertIn("--disable-background-networking", args)
        self.assertIn("--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 0.0.0.0", args)
        self.assertEqual(args[-2], "--")
        self.assertTrue(args[-1].startswith("file://"))
        self.assertIn("hf%20test", args[-1])

        with mock.patch.dict(
            os.environ, {"HYPERFOCUSED_CHROME_NO_SANDBOX": "1"}, clear=False
        ):
            args_ns = build_chrome_args(
                "/bin/chrome",
                html_file,
                profile_dir,
                out_pdf,
                RenderOptions(generate_outlines=False),
            )
        self.assertIn("--no-sandbox", args_ns)
        self.assertNotIn("--generate-pdf-document-outline", args_ns)

    def test_chrome_backend_render_invokes_subprocess_without_shell(self) -> None:
        backend = ChromeBackend(chrome_bin="/fake/chrome")
        doc = Document(meta={}, title="T", blocks=(Para((Text("hi"),)),))
        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "out.pdf"

            def _fake_run(argv: list[str], **kwargs: object) -> SimpleNamespace:
                self.assertFalse(kwargs.get("shell"))
                self.assertEqual(kwargs.get("timeout"), 90)
                self.assertNotIn("--no-sandbox", argv)
                out_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
                return SimpleNamespace(returncode=0, stderr="", stdout="")

            with mock.patch("hyperfocused.render.chrome.subprocess.run", side_effect=_fake_run):
                res = backend.render(doc, _make_preset(), out_pdf, RenderOptions(pdf_standard=""))
            self.assertEqual(res.engine, "chrome")
            self.assertTrue(out_pdf.is_file())


class TestRenderCmd(unittest.TestCase):
    def test_engine_precedence_and_enforced_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "guide.md"
            md.write_text("# Guide\n", encoding="utf-8")
            out_pdf = Path(td) / "guide.pdf"
            doc = Document(meta={}, title="Guide", blocks=(Para((Text("ok"),)),), source_path=md)
            fake = _FakeBackend("typst")
            seen_engines: list[str] = []

            def _factory(eng: str) -> _FakeBackend:
                seen_engines.append(eng)
                return fake

            fake_md_mod = SimpleNamespace(build_document=lambda *a, **k: doc)
            preset = _make_preset(engine_default="chrome", engine_enforce="")

            with (
                mock.patch("hyperfocused.render.cmd.load_preset", return_value=preset),
                mock.patch("hyperfocused.render.cmd.importlib.import_module", return_value=fake_md_mod),
            ):
                args = _render_args(target=md, engine="typst", out=out_pdf, no_audit=True)
                rc = render_cmd.run(args, backend_factory=_factory)
            self.assertEqual(rc, int(ExitCode.OK))
            self.assertEqual(seen_engines, ["typst"])

            enforced_preset = _make_preset(engine_default="chrome", engine_enforce="chrome")
            with (
                mock.patch("hyperfocused.render.cmd.load_preset", return_value=enforced_preset),
                mock.patch("hyperfocused.render.cmd.importlib.import_module", return_value=fake_md_mod),
            ):
                args = _render_args(target=md, engine="typst", out=out_pdf, no_audit=True)
                rc = render_cmd.run(args, backend_factory=_factory)
            self.assertEqual(rc, int(ExitCode.USAGE))

    def test_ua2_and_large_print_compact_return_exit_2(self) -> None:
        args_ua2 = _render_args(target="x.md", pdf_standard="ua-2", no_audit=True)
        self.assertEqual(render_cmd.run(args_ua2), int(ExitCode.USAGE))

        args_lp = _render_args(
            target="x.md", large_print=True, density="compact", no_audit=True
        )
        self.assertEqual(render_cmd.run(args_lp), int(ExitCode.USAGE))

    def test_preset_ua2_rejected_on_chrome_and_missing_manifest_md_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "guide.md"
            md.write_text("# Guide\n", encoding="utf-8")
            doc = Document(meta={}, title="Guide", blocks=(Para((Text("ok"),)),), source_path=md)
            fake_md_mod = SimpleNamespace(build_document=lambda *a, **k: doc)
            bad_preset = _make_preset(engine_default="chrome", pdf_standard="ua-2")
            with (
                mock.patch("hyperfocused.render.cmd.load_preset", return_value=bad_preset),
                mock.patch("hyperfocused.render.cmd.importlib.import_module", return_value=fake_md_mod),
            ):
                args = _render_args(target=md, no_audit=True)
                rc = render_cmd.run(args, backend_factory=lambda e: _FakeBackend(e))
            self.assertEqual(rc, int(ExitCode.USAGE))

            manifest_path = Path(td) / "hyperfocused.toml"
            manifest_path.write_text(
                'schema_version = 1\n'
                '[project]\n'
                'slug = "demo"\n'
                'title = "Demo"\n'
                '[[documents]]\n'
                'path = "missing.md"\n',
                encoding="utf-8",
            )
            args_missing = _render_args(manifest=manifest_path, no_audit=True)
            self.assertEqual(render_cmd.run(args_missing), int(ExitCode.USAGE))

    def test_hard_parse_error_blocks_render(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "bad.md"
            md.write_text("# Bad\n", encoding="utf-8")
            doc = Document(
                meta={},
                title="Bad",
                blocks=(),
                source_path=md,
                diagnostics=(
                    Finding(
                        rule_id="HF-MATH-UNSUPPORTED",
                        severity=Severity.ERROR,
                        message="unsupported macro",
                        path=str(md),
                        line=3,
                    ),
                ),
            )
            fake_md_mod = SimpleNamespace(build_document=lambda *a, **k: doc)
            with (
                mock.patch("hyperfocused.render.cmd.load_preset", return_value=_make_preset()),
                mock.patch("hyperfocused.render.cmd.importlib.import_module", return_value=fake_md_mod),
            ):
                args = _render_args(target=md, no_audit=True)
                rc = render_cmd.run(args, backend_factory=lambda e: _FakeBackend(e))
            self.assertEqual(rc, int(ExitCode.FAIL))

    def test_manifest_mode_renders_documents_and_booklet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "docs").mkdir()
            (root / "ed").mkdir()
            (root / "docs" / "main.md").write_text("# Main\n", encoding="utf-8")
            (root / "ed" / "01.md").write_text("# Ch 1\n", encoding="utf-8")
            manifest_path = root / "hyperfocused.toml"
            manifest_path.write_text(
                'schema_version = 1\n'
                '[project]\n'
                'slug = "demo"\n'
                'title = "Demo"\n'
                '[paths]\n'
                'output_dir = "out"\n'
                '[render]\n'
                'default_engine = "chrome"\n'
                '[[documents]]\n'
                'path = "docs/main.md"\n'
                '[[curiosities]]\n'
                'id = "ed1"\n'
                'title = "Edition 1"\n'
                'preset = "test-preset"\n'
                'source_dir = "ed"\n'
                'chapters = ["01.md"]\n'
                'booklet_filename = "ed1.pdf"\n'
                'render_chapters = false\n',
                encoding="utf-8",
            )
            fake_doc = Document(meta={}, title="Doc", blocks=(Para((Text("ok"),)),))
            fake_md_mod = SimpleNamespace(build_document=lambda *a, **k: fake_doc)
            fake = _FakeBackend("chrome")
            with (
                mock.patch("hyperfocused.render.cmd.load_preset", return_value=_make_preset()),
                mock.patch("hyperfocused.render.cmd.importlib.import_module", return_value=fake_md_mod),
            ):
                args = _render_args(manifest=manifest_path, no_audit=True, json=True)
                rc = render_cmd.run(args, backend_factory=lambda e: fake)
            self.assertEqual(rc, int(ExitCode.OK))
            self.assertEqual(len(fake.calls), 2)
            self.assertTrue(isinstance(fake.calls[0][0], Document))
            self.assertTrue(isinstance(fake.calls[1][0], Booklet))

    def test_css_styles_all_hf_math_classes_and_default_preset_valid(self) -> None:
        from hyperfocused.presets.schema import load_preset

        css = build_css(_make_preset(), RenderOptions())
        for cls in (
            ".hf-num",
            ".hf-ident",
            ".hf-sym",
            ".hf-op",
            ".hf-frac",
            ".hf-frac-num",
            ".hf-frac-den",
            ".hf-sqrt",
            ".hf-sqrt-idx",
            ".hf-sqrt-rad",
            ".hf-sqrt-body",
            ".hf-script",
            ".hf-bigop",
            ".hf-bigop-core",
            ".hf-bigop-sym",
            ".hf-bigop-sup",
            ".hf-bigop-sub",
            ".hf-bigop-body",
            ".hf-delim",
            ".hf-delim-l",
            ".hf-delim-r",
            ".hf-math-text",
            ".hf-math-bf",
            ".hf-math-cal",
            ".hf-math-op",
            ".hf-math-rm",
            ".hf-accent",
            ".hf-matrix",
            ".hf-matrix-pmatrix",
            ".hf-matrix-bmatrix",
            ".hf-matrix-row",
            ".hf-matrix-cell",
            ".hf-cases",
            ".hf-cases-brace",
            ".hf-cases-rows",
            ".hf-cases-row",
            ".hf-cases-expr",
            ".hf-cases-cond",
            ".math-frac",
            ".math-num",
            ".math-den",
        ):
            self.assertIn(cls, css, f"Missing CSS selector {cls}")
        frac_idx = css.index(".hf-frac,")
        frac_block = css[frac_idx : css.index("}", frac_idx)]
        self.assertIn("align-items: stretch;", frac_block)
        self.assertNotIn("width: 100%;", frac_block)
        den_idx = css.index(".hf-frac-den,")
        den_block = css[den_idx : css.index("}", den_idx)]
        self.assertIn("border-top:", den_block)

        loaded = load_preset(render_cmd._DEFAULT_PRESET)
        self.assertEqual(loaded.slug, "executive-brief")

    def test_pdf_audit_heading_parity_preserves_code_and_handles_pdf_spacing(self) -> None:
        from hyperfocused.qa import pdf_audit

        norm = pdf_audit._normalize_heading
        canon = pdf_audit._parity_canonicalize

        # Preserves literal underscores inside inline code while stripping backticks.
        self.assertEqual(
            norm("4. Darkglass `8DgXu_BS` Recipes"),
            "darkglass 8dgxu_bs recipes",
        )
        self.assertEqual(
            norm("Step 2: Pull 5-Tier Encyclopedia MIDI via All Files (`F`)"),
            "step 2: pull 5-tier encyclopedia midi via all files (f)",
        )
        self.assertEqual(
            norm("3. Validated Bass IR Rack (`44.1 kHz`)"),
            "validated bass ir rack (44.1 khz)",
        )
        self.assertEqual(
            norm("Purged Retired Entities (`974 -> 968`)"),
            "purged retired entities (974 -> 968)",
        )

        # Matches extracted PDF text with font-boundary padding spaces around <code>.
        extracted = canon(
            "Step 2: Pull 5-Tier Encyclopedia MIDI via All Files (F ) "
            "Step 3: Compose 3x Base + 1x Turn , Unroll 16 Bars & Record Linear "
            "3. Validated Bass IR Rack (44.1 kHz ) "
            "4. Darkglass 8DgXu_BS  Recipes "
            "Purged Retired Entities (974 -> 968 )"
        )
        for heading in (
            "Step 2: Pull 5-Tier Encyclopedia MIDI via All Files (`F`)",
            "Step 3: Compose `3x Base + 1x Turn`, Unroll 16 Bars & Record Linear",
            "3. Validated Bass IR Rack (`44.1 kHz`)",
            "4. Darkglass `8DgXu_BS` Recipes",
            "Purged Retired Entities (`974 -> 968`)",
        ):
            self.assertIn(canon(norm(heading)), extracted, heading)

        # Does not mask genuinely missing headings.
        self.assertNotIn(canon(norm("Missing Section (`XYZ`)")), extracted)


if __name__ == "__main__":
    unittest.main()
