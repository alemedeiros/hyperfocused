"""Unit tests for Typst PDF/UA-1 emitter, escapers, staging, and TypstBackend."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hyperfocused.models import CalloutSpec
from hyperfocused.parse.ir import (
    ActivityBox,
    Alert,
    Booklet,
    CodeBlock,
    CodeSpan,
    Document,
    Emph,
    Figure,
    Frac,
    Heading,
    Ident,
    ImageInline,
    LineBreak,
    Link,
    ListBlock,
    ListItem,
    MathBlock,
    MathInline,
    Matrix,
    MermaidBlock,
    Num,
    Para,
    Script,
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
from hyperfocused.render.backend import RenderBackend, RenderOptions
from hyperfocused.render.typst import (
    TypstBackend,
    emit_typst,
    escape_typst_markup,
    escape_typst_str,
)
from hyperfocused.svgsafe import SvgSafetyError
from tests._support import has_module, skip_unless_binary

# Minimal valid 1x1 PNG bytes (zero PII).
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_preset(
    *,
    word_em: float = 0.0,
    letter_em: float = 0.0,
    inner_gutter_mm: float = 0.0,
    outer_gutter_mm: float = 0.0,
    no_italics: bool = False,
    full_bleed_bg: bool = False,
    callouts: list[CalloutSpec] | None = None,
) -> Preset:
    return Preset(
        schema_version=1,
        slug="test-preset",
        display_name="Test Preset",
        description="Synthetic preset for unit tests",
        extends="",
        engine=EngineSpec(default="typst", enforce="", pdf_standard="ua-1"),
        page=PageSpec(
            size="A4",
            margin_top_mm=18.0,
            margin_right_mm=18.0,
            margin_bottom_mm=18.0,
            margin_left_mm=18.0,
            inner_gutter_mm=inner_gutter_mm,
            outer_gutter_mm=outer_gutter_mm,
            full_bleed_bg=full_bleed_bg,
        ),
        typography=TypographySpec(
            font_body="Atkinson Hyperlegible Next",
            font_head="Atkinson Hyperlegible Next",
            font_mono="Atkinson Hyperlegible Mono",
            base_pt=10.5,
            lead=1.45,
            h1_pt=20.0,
            h2_pt=14.5,
            h3_pt=11.5,
            letter_em=letter_em,
            word_em=word_em,
            paragraph_spacing_pt=6.0,
            align="left",
            hyphens=False,
        ),
        palette={
            "bg": "#fdfdfc",
            "fg": "#111827",
            "muted": "#4b5563",
            "accent": "#1d4ed8",
            "border": "#cbd5e1",
            "surface": "#f1f5f9",
        },
        contrast=[],
        callouts=callouts or [],
        editorial=EditorialSpec(no_italics=no_italics),
    )


class TestTypstEscapers(unittest.TestCase):
    def test_escape_typst_str(self) -> None:
        raw = 'a\\b"c\nd\re\tf\x00'
        escaped = escape_typst_str(raw)
        self.assertEqual(escaped, r'a\\b\"c\nd\re\tf\u{0}')

    def test_escape_typst_markup_blocks_injections(self) -> None:
        payloads = [
            ('#read("/etc/passwd")', r'\#read("\/etc\/passwd")'),
            ("@foo", r"\@foo"),
            ("$x$", r"\$x\$"),
            ("// line comment", r"\/\/ line comment"),
            ("/* block comment */", r"\/\* block comment \*\/"),
            ("= heading", r"\= heading"),
            ("*b* _i_ `c` <lbl> [blk] + - ~ \\", r"\*b\* \_i\_ \`c\` \<lbl\> \[blk\] \+ \- \~ \\"),
        ]
        for raw, expected in payloads:
            with self.subTest(raw=raw):
                self.assertEqual(escape_typst_markup(raw), expected)


class TestEmitTypst(unittest.TestCase):
    def test_metadata_fallback_title_non_empty(self) -> None:
        doc = Document(meta={}, title="", blocks=(Para((Text("Hello"),)),))
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn('#set document(title: "Untitled Document"', out)

    def test_word_and_letter_spacing(self) -> None:
        preset = _make_preset(word_em=0.2, letter_em=0.05)
        doc = Document(meta={}, title="Spacing", blocks=(Para((Text("Words"),)),))
        out = emit_typst(doc, preset, RenderOptions())
        self.assertIn("spacing: 100% + 0.2em", out)
        self.assertNotIn("spacing: 0.2em", out)
        self.assertIn("tracking: 0.05em", out)

    def test_print_cmyk_k100_and_screen_bg(self) -> None:
        preset = _make_preset(full_bleed_bg=True)
        doc = Document(meta={}, title="Ink", blocks=(Para((Text("Body"),)),))

        print_out = emit_typst(
            doc, preset, RenderOptions(medium="print", ink_mode="cmyk-k100")
        )
        self.assertIn("fill: none,", print_out)
        self.assertIn("fill: cmyk(0%, 0%, 0%, 100%)", print_out)

        screen_out = emit_typst(doc, preset, RenderOptions(medium="screen", ink_mode="rgb"))
        self.assertIn('fill: rgb("#fdfdfc"),', screen_out)

    def test_asymmetric_duplex_gutters(self) -> None:
        preset = _make_preset(inner_gutter_mm=22.0, outer_gutter_mm=13.0)
        doc = Document(meta={}, title="Duplex", blocks=(Para((Text("Hi"),)),))
        out = emit_typst(doc, preset, RenderOptions(medium="print"))
        self.assertIn("margin: (inside: 22mm, outside: 13mm, top: 18mm, bottom: 18mm),", out)

    def test_no_italics_rule(self) -> None:
        preset = _make_preset(no_italics=True)
        doc = Document(meta={}, title="NoItal", blocks=(Para((Emph((Text("Note"),)),)),))
        out = emit_typst(doc, preset, RenderOptions())
        self.assertIn('#show emph: set text(style: "normal", weight: "bold")', out)

    def test_math_uses_dollar_syntax_never_content_brackets(self) -> None:
        inline_node = MathInline(
            raw=r"\frac{a}{b}",
            ast=Frac(Ident("a"), Ident("b")),
            alt="",
        )
        block_node = MathBlock(
            raw="x^2",
            ast=Script(Ident("x"), sup=Num("2")),
            alt="",
        )
        doc = Document(
            meta={},
            title="Math",
            blocks=(
                Para((Text("Ratio "), inline_node)),
                block_node,
            ),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn('#math.equation(alt: "a over b", $frac(a, b)$)', out)
        self.assertIn(
            '#math.equation(block: true, alt: "x squared", $ x^2 $)', out
        )
        self.assertNotIn("#math.equation(alt:", out.replace('#math.equation(alt: "', ""))
        for line in out.splitlines():
            if "#math.equation(" in line:
                self.assertNotIn(", [", line)
                self.assertIn("$", line)

    def test_math_empty_alt_gets_non_empty_fallback(self) -> None:
        doc = Document(
            meta={},
            title="MathAlt",
            blocks=(Para((MathInline(raw="", ast=None, alt=""),)),),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn('#math.equation(alt: "mathematical expression", $""$)', out)

    def test_callouts_ansi_z535_triangle_and_sticky(self) -> None:
        alerts = [
            CalloutSpec(
                kind="WARNING",
                label="WARNING",
                fg="#7c2d12",
                bg="#fff7ed",
                border="#c2410c",
                safety_triangle=True,
                sticky=True,
                border_width_pt=3.0,
                badge_fg="#ffffff",
                badge_bg="#c2410c",
            ),
            CalloutSpec(
                kind="NOTICE",
                label="NOTICE",
                fg="#1e3a8a",
                bg="#eff6ff",
                border="#1d4ed8",
                safety_triangle=False,
                sticky=False,
                border_width_pt=2.5,
                badge_fg="#ffffff",
                badge_bg="#1d4ed8",
            ),
        ]
        doc = Document(
            meta={},
            title="Safety",
            blocks=(
                Alert(kind="WARNING", title_inlines=(), blocks=(Para((Text("Hot surface"),)),)),
                Alert(kind="NOTICE", title_inlines=(), blocks=(Para((Text("Keep dry"),)),)),
            ),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions(), alerts=alerts)
        self.assertIn("#block(sticky: true, breakable: false", out)
        # Exactly one safety triangle (for WARNING, none for NOTICE).
        self.assertEqual(out.count("#polygon("), 1)
        self.assertIn("#pdf.artifact[#box(", out)

    def test_code_block_with_backticks_uses_raw_call(self) -> None:
        md_snippet = '```markdown\n# Heading\nUse `code` and "quotes"\n```'
        doc = Document(
            meta={},
            title="Code",
            blocks=(CodeBlock(lang="markdown", text=md_snippet),),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn('#raw("```markdown\\n# Heading\\nUse `code` and \\"quotes\\"\\n```", block: true, lang: "markdown")', out)
        self.assertNotIn("\n```markdown", out)

    def test_table_emits_figure_and_table_header(self) -> None:
        tbl = Table(
            headers=((Text("Key"),), (Text("Value"),)),
            alignments=("left", "right"),
            rows=(((Text("k1"),), (CodeSpan("v1"),)),),
        )
        doc = Document(meta={}, title="Tables", blocks=(tbl,))
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn("#figure(\n  table(", out)
        self.assertIn("columns: 2,", out)
        self.assertIn("table.header([#strong[Key]], [#strong[Value]]),", out)

    def test_figure_and_checkbox_and_thematic_break(self) -> None:
        doc = Document(
            meta={},
            title="Visuals",
            blocks=(
                Figure(src="img/a.png", alt="Diagram A", caption_inlines=(Text("Cap"),)),
                ListBlock(
                    ordered=False,
                    start=1,
                    items=(
                        ListItem(checked=True, blocks=(Para((Text("Done"),)),)),
                        ListItem(checked=False, blocks=(Para((Text("Todo"),)),)),
                    ),
                ),
                ThematicBreak(),
            ),
        )
        out = emit_typst(
            doc,
            _make_preset(),
            RenderOptions(),
            staged_assets={"img/a.png": "assets/0001.png"},
        )
        self.assertIn('image("assets/0001.png", alt: "Diagram A", width: 100%)', out)
        self.assertIn("caption: [Cap],", out)
        self.assertIn("#pdf.artifact[#box(width: 9pt, height: 9pt,", out)
        self.assertIn("#pdf.artifact[#line(length: 100%,", out)

    def test_booklet_cover_not_heading_and_toc_level_1(self) -> None:
        ch1 = Document(
            meta={},
            title="First Chapter",
            blocks=(
                Heading(level=1, inlines=(Text("First Chapter"),), raw_text="First Chapter"),
                Heading(level=2, inlines=(Text("Section A"),), raw_text="Section A"),
                Heading(level=4, inlines=(Text("Clamped"),), raw_text="Clamped"),
            ),
        )
        booklet = Booklet(
            title="Workbench Booklet",
            subtitle="Field Edition",
            meta={"author": "Test Author"},
            intro_note="Keep beside bench.",
            chapters=(ch1,),
        )
        out = emit_typst(booklet, _make_preset(), RenderOptions())
        self.assertNotIn("= Workbench Booklet", out)
        self.assertIn("= Table of Contents", out)
        self.assertIn("= First Chapter", out)
        # H2 shifted under chapter H1 becomes H3? Wait: H1 is skipped as dup, H2 -> +1 = H3 clamped to prev(1)+1 = 2!
        self.assertIn("== Section A", out)
        self.assertIn("=== Clamped", out)
        self.assertIn("#pdf.artifact[#block(width: 56pt", out)

    def test_lang_with_region_split(self) -> None:
        doc = Document(meta={}, title="Lang", blocks=(Para((Text("Hello"),)),))
        out = emit_typst(doc, _make_preset(), RenderOptions(lang_override="en-US"))
        self.assertIn('lang: "en", region: "US"', out)

    def test_injection_escaped_in_prose_and_unsafe_link_stripped(self) -> None:
        doc = Document(
            meta={},
            title="Sec",
            blocks=(
                Para(
                    (
                        Text('#read("/etc/passwd") @ref $math$'),
                        LineBreak(soft=True),
                        Link(href="javascript:alert(1)", title="", inlines=(Text("Click"),)),
                    )
                ),
            ),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn(r'\#read("\/etc\/passwd") \@ref \$math\$', out)
        self.assertNotIn('#link("javascript:', out)
        self.assertIn("Click", out)


class TestTypstBackend(unittest.TestCase):
    def test_implements_protocol(self) -> None:
        backend = TypstBackend()
        self.assertIsInstance(backend, RenderBackend)
        self.assertEqual(backend.name, "typst")

    def test_ua2_rejected_with_value_error(self) -> None:
        backend = TypstBackend()
        doc = Document(meta={}, title="T", blocks=(Para((Text("x"),)),))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            backend.render(
                doc,
                _make_preset(),
                Path(tmp) / "out.pdf",
                RenderOptions(pdf_standard="ua-2"),
            )

    def test_symlink_asset_rejected_in_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            secret = Path(tmp) / "outside.png"
            secret.write_bytes(_TINY_PNG)
            link = root / "evil.png"
            link.symlink_to(secret)

            doc = Document(
                meta={},
                title="Sym",
                blocks=(Figure(src="evil.png", alt="Evil"),),
            )
            backend = TypstBackend()
            with (
                mock.patch.object(backend, "is_available", return_value=(True, "typst 0.15.1")),
                mock.patch(
                    "hyperfocused.render.typst._discover_typst_bin",
                    return_value=("/usr/bin/typst", ""),
                ),
                self.assertRaises(ValueError),
            ):
                backend.render(
                    doc,
                    _make_preset(),
                    Path(tmp) / "out.pdf",
                    RenderOptions(project_root=root),
                )

    def test_svg_sanitization_rejects_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            bad_svg = root / "bad.svg"
            bad_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                encoding="utf-8",
            )
            doc = Document(
                meta={},
                title="SvgBad",
                blocks=(Figure(src="bad.svg", alt="Bad"),),
            )
            backend = TypstBackend()
            with (
                mock.patch.object(backend, "is_available", return_value=(True, "typst 0.15.1")),
                mock.patch(
                    "hyperfocused.render.typst._discover_typst_bin",
                    return_value=("/usr/bin/typst", ""),
                ),
                self.assertRaises(SvgSafetyError),
            ):
                backend.render(
                    doc,
                    _make_preset(),
                    Path(tmp) / "out.pdf",
                    RenderOptions(project_root=root),
                )

    def test_exact_cli_argv_and_stage_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            img = root / "pic.png"
            img.write_bytes(_TINY_PNG)
            out_pdf = Path(tmp) / "out" / "result.pdf"

            doc = Document(
                meta={},
                title="CLI Check",
                blocks=(
                    Para((Text("Hello"), ImageInline(src="pic.png", alt="Tiny"))),
                ),
            )
            captured: dict[str, object] = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = list(cmd)
                captured["kwargs"] = dict(kwargs)
                stage_idx = cmd.index("--root") + 1
                stage_dir = Path(cmd[stage_idx])
                doc_typ = Path(cmd[cmd.index("--") + 1])
                captured["doc_inside_stage"] = doc_typ.is_relative_to(stage_dir)
                captured["stage_assets_regular"] = all(
                    not p.is_symlink() for p in (stage_dir / "assets").iterdir()
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            backend = TypstBackend()
            with (
                mock.patch.object(backend, "is_available", return_value=(True, "typst 0.15.1")),
                mock.patch(
                    "hyperfocused.render.typst._discover_typst_bin",
                    return_value=("/opt/fake/typst", ""),
                ),
                mock.patch("subprocess.run", side_effect=fake_run),
            ):
                res = backend.render(
                    doc,
                    _make_preset(),
                    out_pdf,
                    RenderOptions(project_root=root, pdf_standard="ua-1"),
                )

            cmd = captured["cmd"]
            assert isinstance(cmd, list)
            self.assertEqual(cmd[0], "/opt/fake/typst")
            self.assertEqual(cmd[1], "compile")
            self.assertIn("--font-path", cmd)
            self.assertIn("--ignore-system-fonts", cmd)
            self.assertEqual(cmd[cmd.index("--pdf-standard") + 1], "ua-1")
            self.assertIn("--root", cmd)
            self.assertIn("--", cmd)
            self.assertEqual(cmd[-1], str(out_pdf.resolve()))
            self.assertTrue(captured["doc_inside_stage"])
            self.assertTrue(captured["stage_assets_regular"])
            kwargs = captured["kwargs"]
            assert isinstance(kwargs, dict)
            self.assertIs(kwargs["shell"], False)
            self.assertEqual(kwargs["timeout"], 90)
            self.assertEqual(res.engine, "typst")
            self.assertEqual(res.pdf_standard, "ua-1")

    def test_version_gate_rejects_old_typst(self) -> None:
        backend = TypstBackend()
        with (
            mock.patch(
                "hyperfocused.render.typst._discover_typst_bin",
                return_value=("/opt/fake/typst", ""),
            ),
            mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["/opt/fake/typst", "--version"], 0, stdout="typst 0.14.1\n", stderr=""
                ),
            ),
        ):
            ok, reason = backend.is_available()
        self.assertFalse(ok)
        self.assertIn("0.14.2", reason)

    @skip_unless_binary("typst")
    def test_real_typst_compile_booklet_ua1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "diag.png").write_bytes(_TINY_PNG)
            out_pdf = Path(tmp) / "booklet.pdf"

            ch1 = Document(
                meta={},
                title="Safety & Setup",
                blocks=(
                    Heading(level=1, inlines=(Text("Safety & Setup"),), raw_text="Safety & Setup"),
                    Alert(
                        kind="WARNING",
                        title_inlines=(),
                        blocks=(Para((Text("Unplug power before opening."),)),),
                    ),
                    Alert(
                        kind="NOTICE",
                        title_inlines=(),
                        blocks=(Para((Text("Store dry."),)),),
                    ),
                    Para(
                        (
                            Text('Escaped #read("/etc/passwd") @foo $x$ // /* = '),
                            Strong((Text("Bold"),)),
                            Text(" "),
                            Emph((Text("Emph"),)),
                            Text(" "),
                            CodeSpan("a`b"),
                            Text(" "),
                            MathInline(raw=r"\frac{a}{b}", ast=Frac(Ident("a"), Ident("b"))),
                            Text(" "),
                            Link(href="https://example.org", title="", inlines=(Text("Ref"),)),
                        )
                    ),
                    MathBlock(raw="x^2", ast=Script(Ident("x"), sup=Num("2"))),
                    Table(
                        headers=((Text("Param"),), (Text("Value"),)),
                        alignments=("left", "right"),
                        rows=(((Text("Torque"),), (Text("4 Nm"),)),),
                    ),
                    Figure(
                        src="diag.png",
                        alt="Sample diagram",
                        caption_inlines=(Text("Fig 1."),),
                    ),
                    ListBlock(
                        ordered=False,
                        start=1,
                        items=(
                            ListItem(checked=True, blocks=(Para((Text("Check 1"),)),)),
                            ListItem(checked=False, blocks=(Para((Text("Check 2"),)),)),
                        ),
                    ),
                    CodeBlock(lang="markdown", text="```md\n# Title\n```"),
                    ActivityBox(title="Bench Check", blocks=(Para((Text("Verify fit."),)),)),
                    MermaidBlock(
                        diagram_id="m1",
                        raw="flowchart LR\nA-->B",
                        svg_bytes=(
                            b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20">'
                            b'<rect width="40" height="20" fill="#e2e8f0"/></svg>'
                        ),
                    ),
                    ThematicBreak(),
                ),
            )
            booklet = Booklet(
                title="Test Booklet",
                subtitle="PDF/UA-1 Smoke",
                meta={"author": "QA"},
                intro_note="Zero PII test.",
                chapters=(ch1,),
            )
            preset = _make_preset(
                word_em=0.12,
                letter_em=0.02,
                inner_gutter_mm=22.0,
                outer_gutter_mm=13.0,
                no_italics=True,
            )
            res = TypstBackend().render(
                booklet,
                preset,
                out_pdf,
                RenderOptions(
                    medium="print",
                    ink_mode="cmyk-k100",
                    pdf_standard="ua-1",
                    project_root=root,
                    lang_override="en-US",
                ),
            )
            self.assertTrue(res.out_path.is_file())
            raw_pdf = res.out_path.read_bytes()
            self.assertTrue(raw_pdf.startswith(b"%PDF-"))
            for marker in (
                b"/StructTreeRoot",
                b"/Lang",
                b"pdfuaid",
                b"/MarkInfo",
                b"/Marked true",
                b"a over b",
                b"Sample diagram",
                b"/THead",
                b"/TH",
                b"/TD",
                b"/TBody",
            ):
                with self.subTest(pdf_marker=marker):
                    self.assertIn(marker, raw_pdf)
            if has_module("pypdf"):
                self.assertGreaterEqual(res.pages, 2)
            self.assertEqual(res.pdf_standard, "ua-1")
            self.assertEqual(res.warnings, [], f"unexpected Typst warnings: {res.warnings}")

    def test_traversal_outside_project_root_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            secret = Path(tmp) / "secret.png"
            secret.write_bytes(_TINY_PNG)
            doc = Document(
                meta={},
                title="Trav",
                blocks=(Figure(src="../secret.png", alt="Secret"),),
            )
            backend = TypstBackend()
            with (
                mock.patch.object(backend, "is_available", return_value=(True, "typst 0.15.1")),
                mock.patch(
                    "hyperfocused.render.typst._discover_typst_bin",
                    return_value=("/opt/fake/typst", ""),
                ),
                self.assertRaises(ValueError),
            ):
                backend.render(
                    doc,
                    _make_preset(),
                    Path(tmp) / "out.pdf",
                    RenderOptions(project_root=root),
                )

    def test_mermaid_without_svg_modes(self) -> None:
        doc = Document(
            meta={},
            title="Mermaid",
            blocks=(MermaidBlock(diagram_id="m1", raw="graph TD\nA-->B", svg_bytes=None),),
        )
        raw_out = emit_typst(doc, _make_preset(), RenderOptions(allow_raw_mermaid=True))
        self.assertIn('lang: "mermaid"', raw_out)
        with self.assertRaises(ValueError):
            emit_typst(doc, _make_preset(), RenderOptions(strict=True, allow_raw_mermaid=False))

    def test_wide_table_uses_figure_and_table_header(self) -> None:
        tbl = Table(
            headers=((Text("A"),), (Text("B"),), (Text("C"),)),
            alignments=("left", "center", "right"),
            rows=(((Text("1"),), (Text("2"),), (Text("3"),)),),
            size_class="wide",
        )
        doc = Document(meta={}, title="Wide", blocks=(tbl,))
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn("show table.cell: set text(size:", out)
        self.assertIn("table.header([#strong[A]], [#strong[B]], [#strong[C]]),", out)

    def test_vmatrix_delim_and_empty_table_and_num_comment_escape(self) -> None:
        mat = Matrix(rows=((Num("1"), Num("2")), (Num("3"), Num("4"))), delim="Vmatrix")
        evil_num = Num("1//comment")
        empty_tbl = Table(headers=(), alignments=(), rows=())
        bad_badge = CalloutSpec(
            kind="NOTE",
            label="NOTE",
            fg="#111827",
            bg="#f0f9ff",
            border='red) #read("/etc/passwd") (',
            badge_fg="#ffffff",
            badge_bg="not-a-color",
        )
        doc = Document(
            meta={},
            title="Regressions",
            blocks=(
                MathBlock(raw="V", ast=mat, alt="double-bar matrix"),
                MathBlock(raw="1//comment", ast=evil_num, alt="comment number"),
                empty_tbl,
                Alert(kind="NOTE", title_inlines=(), blocks=(Para((Text("Safe"),)),)),
            ),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions(), alerts=[bad_badge])
        self.assertIn('mat(delim: "\u2016", 1, 2; 3, 4)', out)
        self.assertNotIn('delim: "||"', out)
        self.assertIn('"1//comment"', out)
        self.assertIn("columns: 1,", out)
        self.assertNotIn("columns: 0,", out)
        self.assertNotIn('#read("/etc/passwd")', out)

    def test_intermediate_symlink_dir_rejected_without_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = Path(tmp) / "docdir"
            doc_dir.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "pic.png").write_bytes(_TINY_PNG)
            (doc_dir / "linksub").symlink_to(outside)

            doc = Document(
                meta={},
                title="MidSym",
                source_path=doc_dir / "guide.md",
                blocks=(Figure(src="linksub/pic.png", alt="Escaped"),),
            )
            backend = TypstBackend()
            with (
                mock.patch.object(backend, "is_available", return_value=(True, "typst 0.15.1")),
                mock.patch(
                    "hyperfocused.render.typst._discover_typst_bin",
                    return_value=("/opt/fake/typst", ""),
                ),
                self.assertRaises(ValueError),
            ):
                backend.render(
                    doc,
                    _make_preset(),
                    Path(tmp) / "out.pdf",
                    RenderOptions(project_root=None),
                )

    @skip_unless_binary("typst")
    def test_real_typst_compile_vmatrix_and_empty_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "reg.pdf"
            doc = Document(
                meta={},
                title="Typst Edge Cases",
                blocks=(
                    MathBlock(
                        raw="V",
                        ast=Matrix(rows=((Num("1"), Num("0")), (Num("0"), Num("1"))), delim="Vmatrix"),
                        alt="identity norm",
                    ),
                    MathBlock(raw="1//2", ast=Num("1//2"), alt="literal slash slash"),
                    Table(headers=(), alignments=(), rows=()),
                ),
            )
            res = TypstBackend().render(
                doc,
                _make_preset(),
                out_pdf,
                RenderOptions(pdf_standard="ua-1"),
            )
            self.assertTrue(res.out_path.is_file())
            self.assertEqual(res.warnings, [], f"unexpected warnings: {res.warnings}")

    def test_typst_backend_accepts_alerts_kwarg(self) -> None:
        custom_alert = CalloutSpec(
            kind="BENCH",
            label="BENCH NOTE",
            fg="#111827",
            bg="#f8fafc",
            border="#1d4ed8",
        )
        backend = TypstBackend(alerts=(custom_alert,))
        doc = Document(
            meta={},
            title="Alerts",
            blocks=(Alert(kind="BENCH", title_inlines=(), blocks=(Para((Text("Check"),)),)),),
        )
        captured: dict[str, object] = {}

        def fake_emit(*args: object, **kwargs: object) -> str:
            captured["alerts"] = kwargs.get("alerts")
            return "= Alerts\n"

        with (
            mock.patch("hyperfocused.render.typst.TypstBackend.is_available", return_value=(True, "typst 0.15.1")),
            mock.patch("hyperfocused.render.typst._discover_typst_bin", return_value=("/usr/bin/typst", "")),
            mock.patch("hyperfocused.render.typst.emit_typst", side_effect=fake_emit),
            mock.patch(
                "hyperfocused.render.typst.subprocess.run",
                return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            ),
            tempfile.TemporaryDirectory() as tmp,
        ):
            backend.render(doc, _make_preset(), Path(tmp) / "out.pdf", RenderOptions(pdf_standard="ua-1"))
        self.assertEqual(captured["alerts"], (custom_alert,))

    def test_standalone_document_emits_h1_and_left_aligned_tables(self) -> None:
        doc = Document(
            meta={},
            title="Power & Heat",
            blocks=(
                Para((Text("Intro body."),)),
                Heading(2, (Text("Key Formulas"),), "Key Formulas", 3),
                Table(
                    headers=((Text("Symbol"),), (Text("Unit"),)),
                    alignments=("left", "left"),
                    rows=(((Text("V"),), (Text("Volt"),)),),
                ),
            ),
        )
        out = emit_typst(doc, _make_preset(), RenderOptions())
        self.assertIn("\n= Power & Heat\n\nIntro body.", out)
        self.assertIn("== Key Formulas\n\n", out)
        self.assertIn("#show figure.where(kind: table): set align(left)", out)

        doc_with_h1 = Document(
            meta={},
            title="Already Headed",
            blocks=(
                Heading(1, (Text("Already Headed"),), "Already Headed", 1),
                Para((Text("Body."),)),
            ),
        )
        out_h1 = emit_typst(doc_with_h1, _make_preset(), RenderOptions())
        self.assertEqual(out_h1.count("\n= Already Headed\n"), 1)


if __name__ == "__main__":
    unittest.main()
