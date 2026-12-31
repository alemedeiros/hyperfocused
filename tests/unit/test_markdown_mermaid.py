"""Unit tests for Markdown-to-IR parser and fail-closed Mermaid resolver."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hyperfocused.models import CalloutSpec, Severity
from hyperfocused.parse.ir import (
    ActivityBox,
    Alert,
    CodeBlock,
    CodeSpan,
    Emph,
    Figure,
    Heading,
    Link,
    ListBlock,
    MathBlock,
    MathInline,
    MermaidBlock,
    Para,
    Strong,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.parse.markdown import build_document, classify_link
from hyperfocused.parse.mermaid import (
    MermaidResolutionError,
    extract_mermaid_id,
    resolve_mermaid,
)
from hyperfocused.presets.schema import (
    EditorialSpec,
    EngineSpec,
    PageSpec,
    Preset,
    TypographySpec,
)
from tests._support import skip_unless_module

_VALID_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
_UNSAFE_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


class TestMermaidResolver(unittest.TestCase):
    def test_extract_id(self) -> None:
        self.assertEqual(extract_mermaid_id("%% id: arch-flow\ngraph TD\nA-->B"), "arch-flow")
        self.assertEqual(extract_mermaid_id("graph TD\nA-->B"), "")

    def test_resolve_mapped_svg_inside_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svg_file = root / "assets" / "flow.svg"
            svg_file.parent.mkdir(parents=True)
            svg_file.write_bytes(_VALID_SVG)
            with mock.patch("hyperfocused.parse.mermaid.shutil.which", return_value=None):
                block, diags = resolve_mermaid(
                    "%% id: flow\ngraph TD\nA-->B\n",
                    mermaid_map={"flow": "assets/flow.svg"},
                    project_root=root,
                    line=12,
                    source_path=Path("doc.md"),
                )
            self.assertEqual(diags, [])
            self.assertIsInstance(block, MermaidBlock)
            self.assertEqual(block.diagram_id, "flow")
            self.assertEqual(block.svg_bytes, _VALID_SVG)
            self.assertEqual(block.line, 12)

    def test_rejects_symlink_svg_and_parent_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside:
            root = Path(td)
            ext_svg = Path(outside) / "real.svg"
            ext_svg.write_bytes(_VALID_SVG)
            sym_svg = root / "link.svg"
            os.symlink(ext_svg, sym_svg)

            with self.assertRaises(MermaidResolutionError) as ctx:
                resolve_mermaid(
                    "%% id: sym\ngraph TD\nA-->B",
                    mermaid_map={"sym": "link.svg"},
                    project_root=root,
                )
            self.assertEqual(ctx.exception.finding.rule_id, "HF-MERMAID-UNRESOLVED")

            ext_dir = Path(outside) / "dir"
            ext_dir.mkdir()
            (ext_dir / "d.svg").write_bytes(_VALID_SVG)
            os.symlink(ext_dir, root / "linked_dir")
            with self.assertRaises(MermaidResolutionError):
                resolve_mermaid(
                    "%% id: symdir\ngraph TD\nA-->B",
                    mermaid_map={"symdir": "linked_dir/d.svg"},
                    project_root=root,
                )

    def test_rejects_traversal_and_absolute_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for bad in ("../outside.svg", "/etc/passwd", "."):
                with self.assertRaises(MermaidResolutionError):
                    resolve_mermaid(
                        "%% id: bad\ngraph TD\nA-->B",
                        mermaid_map={"bad": bad},
                        project_root=root,
                    )

    def test_rejects_unsafe_mapped_svg_via_svgsafe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_svg = root / "bad.svg"
            bad_svg.write_bytes(_UNSAFE_SVG)
            with self.assertRaises(MermaidResolutionError) as ctx:
                resolve_mermaid(
                    "%% id: xss\ngraph TD\nA-->B",
                    mermaid_map={"xss": "bad.svg"},
                    project_root=root,
                )
            self.assertEqual(ctx.exception.finding.rule_id, "HF-MERMAID-UNRESOLVED")
            self.assertIn("script", ctx.exception.finding.message.lower())

    def test_mmdc_rejects_security_level_loose_and_antiscript(self) -> None:
        unsafe_diagrams = [
            "%%{init: {'securityLevel': 'loose'}}%%\ngraph TD\nA-->B",
            "%%{init: {'theme': 'base', 'mode': 'antiscript'}}%%\ngraph TD\nA-->B",
            "securityLevel: loose\ngraph TD\nA-->B",
        ]
        for text in unsafe_diagrams:
            with (
                self.subTest(text=text),
                mock.patch("hyperfocused.parse.mermaid.shutil.which", return_value="/usr/bin/mmdc"),
                mock.patch("hyperfocused.parse.mermaid.subprocess.run") as run_mock,
            ):
                with self.assertRaises(MermaidResolutionError) as ctx:
                    resolve_mermaid(text, allow_raw=True)
                self.assertEqual(ctx.exception.finding.rule_id, "HF-MERMAID-UNRESOLVED")
                run_mock.assert_not_called()

    def test_mmdc_strict_config_and_svgsafe(self) -> None:
        captured: dict[str, object] = {}

        def fake_run(cmd: list[str], **kwargs: object) -> mock.Mock:
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            cfg_idx = cmd.index("-c") + 1
            out_idx = cmd.index("-o") + 1
            captured["cfg"] = json.loads(Path(cmd[cfg_idx]).read_text(encoding="utf-8"))
            Path(cmd[out_idx]).write_bytes(_VALID_SVG)
            return mock.Mock(returncode=0, stderr=b"")

        with (
            mock.patch("hyperfocused.parse.mermaid.shutil.which", return_value="/fake/mmdc"),
            mock.patch("hyperfocused.parse.mermaid.subprocess.run", side_effect=fake_run),
        ):
            block, diags = resolve_mermaid("%% id: ok\ngraph TD\nA-->B")

        self.assertEqual(diags, [])
        self.assertEqual(block.svg_bytes, _VALID_SVG)
        self.assertEqual(captured["kwargs"]["shell"], False)  # type: ignore[index]
        self.assertEqual(captured["kwargs"]["timeout"], 30)  # type: ignore[index]
        self.assertEqual(
            captured["cfg"],
            {"securityLevel": "strict", "htmlLabels": False, "maxTextSize": 50000},
        )

    def test_mmdc_allows_loose_word_outside_directive(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> mock.Mock:
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).write_bytes(_VALID_SVG)
            return mock.Mock(returncode=0, stderr=b"")

        diagram = "%%{init: {'theme':'neutral'}}%%\ngraph TD\nA[loose screw]-->B"
        with (
            mock.patch("hyperfocused.parse.mermaid.shutil.which", return_value="/fake/mmdc"),
            mock.patch("hyperfocused.parse.mermaid.subprocess.run", side_effect=fake_run) as run_mock,
        ):
            block, diags = resolve_mermaid(diagram)

        self.assertEqual(diags, [])
        self.assertEqual(block.svg_bytes, _VALID_SVG)
        run_mock.assert_called_once()

    def test_allow_raw_emits_warning_and_default_fails_closed(self) -> None:
        with mock.patch("hyperfocused.parse.mermaid.shutil.which", return_value=None):
            block, diags = resolve_mermaid("graph TD\nA-->B", allow_raw=True)
            self.assertEqual(block.svg_bytes, b"")
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].rule_id, "HF-MERMAID-RAW")
            self.assertEqual(diags[0].severity, Severity.WARNING)

            with self.assertRaises(MermaidResolutionError) as ctx:
                resolve_mermaid("graph TD\nA-->B", allow_raw=False)
            self.assertEqual(ctx.exception.finding.rule_id, "HF-MERMAID-UNRESOLVED")
            self.assertEqual(ctx.exception.finding.severity, Severity.ERROR)


class TestLinkClassification(unittest.TestCase):
    def test_classify_link(self) -> None:
        cases = [
            ("https://example.com/a", "external"),
            ("http://example.com", "external"),
            ("mailto:user@example.com", "external"),
            ("#section-1", "anchor"),
            ("chapter-2.md", "relative_md"),
            ("./docs/intro.md#top", "relative_md"),
            ("file:///etc/passwd", "file_uri"),
            ("FILE:///tmp/test.txt", "file_uri"),
            ("assets/diagram.svg", "local_other"),
        ]
        for href, expected in cases:
            with self.subTest(href=href):
                self.assertEqual(classify_link(href), expected)


class TestMissingMarkdownIt(unittest.TestCase):
    def test_missing_dependency_raises_runtime_error(self) -> None:
        import builtins

        real_import = builtins.__import__

        def fake_import(name: str, *args: object, **kwargs: object) -> object:
            if name == "markdown_it" or name.startswith("markdown_it."):
                raise ModuleNotFoundError("No module named 'markdown_it'")
            return real_import(name, *args, **kwargs)

        with (
            mock.patch("builtins.__import__", side_effect=fake_import),
            self.assertRaises(RuntimeError) as ctx,
        ):
            build_document("# Hello")
        self.assertIn("missing dependency: markdown-it-py", str(ctx.exception))


@skip_unless_module("markdown_it")
class TestMarkdownParser(unittest.TestCase):
    def test_html_false_escapes_script_and_iframe(self) -> None:
        src = (
            "Before <script>alert(1)</script> after\n\n"
            '<iframe src="https://evil.example"></iframe>\n'
        )
        doc = build_document(src)
        self.assertEqual(len(doc.blocks), 2)
        p0, p1 = doc.blocks
        self.assertIsInstance(p0, Para)
        self.assertIsInstance(p1, Para)
        assert isinstance(p0, Para) and isinstance(p1, Para)
        joined0 = "".join(n.text for n in p0.inlines if isinstance(n, Text))
        joined1 = "".join(n.text for n in p1.inlines if isinstance(n, Text))
        self.assertIn("<script>alert(1)</script>", joined0)
        self.assertIn('<iframe src="https://evil.example"></iframe>', joined1)

    def test_h1_meta_and_nav_footer(self) -> None:
        src = (
            "# Guide Title\n\n"
            "- **Author**: Editorial Team\n"
            "- **Level:** Intermediate\n\n"
            "Body paragraph.\n\n"
            "[← Prev](ch1.md) | [Index](index.md) | [Next →](ch3.md)\n"
        )
        doc = build_document(src)
        self.assertEqual(doc.title, "Guide Title")
        self.assertEqual(doc.meta, {"Author": "Editorial Team", "Level": "Intermediate"})
        self.assertEqual(len(doc.blocks), 1)
        self.assertIsInstance(doc.blocks[0], Para)
        self.assertEqual(len(doc.nav_footer), 3)
        self.assertEqual([lnk.kind for lnk in doc.nav_footer], ["relative_md"] * 3)

    def test_alert_parses_inline_markdown_in_title(self) -> None:
        src = (
            "> [!WARNING] Check **voltage** and `GND` *first*\n"
            "> Follow safety rules.\n"
        )
        doc = build_document(src)
        self.assertEqual(len(doc.blocks), 1)
        alert = doc.blocks[0]
        self.assertIsInstance(alert, Alert)
        assert isinstance(alert, Alert)
        self.assertEqual(alert.kind, "WARNING")
        self.assertTrue(any(isinstance(n, Strong) for n in alert.title_inlines))
        self.assertTrue(any(isinstance(n, CodeSpan) and n.text == "GND" for n in alert.title_inlines))
        self.assertTrue(any(isinstance(n, Emph) for n in alert.title_inlines))
        self.assertEqual(len(alert.blocks), 1)

    def test_custom_callout_title_match(self) -> None:
        spec = CalloutSpec(
            kind="SAFETY",
            label="Safety",
            fg="#111111",
            bg="#fff3cd",
            border="#d39e00",
            title_match=r"safety check",
        )
        src = "> [!NOTE] Safety Check required\n> Wear goggles.\n"
        doc = build_document(src, custom_callouts=[spec])
        alert = doc.blocks[0]
        assert isinstance(alert, Alert)
        self.assertEqual(alert.kind, "SAFETY")

        src2 = "> [!CUSTOM] Safety Check required\n> Wear goggles.\n"
        doc2 = build_document(src2, custom_callouts=[spec])
        alert2 = doc2.blocks[0]
        assert isinstance(alert2, Alert)
        self.assertEqual(alert2.kind, "SAFETY")

        warning_spec = CalloutSpec(
            kind="WARNING",
            label="Warning",
            fg="#111111",
            bg="#fff3cd",
            border="#d39e00",
        )
        src3 = "> [!WARNING] Safety Check required\n> Wear goggles.\n"
        doc3 = build_document(src3, custom_callouts=[warning_spec, spec])
        alert3 = doc3.blocks[0]
        assert isinstance(alert3, Alert)
        self.assertEqual(alert3.kind, "SAFETY")

    def test_blockquote_math_diagnostic_not_duplicated(self) -> None:
        spec = CalloutSpec(
            kind="SAFETY",
            label="Safety",
            fg="#111111",
            bg="#fff3cd",
            border="#d39e00",
            title_match=r"safety check",
        )
        for callouts in ((), (spec,)):
            with self.subTest(callouts=bool(callouts)):
                doc = build_document("> $\\bogus$\n", custom_callouts=callouts)
                unsupported = [d for d in doc.diagnostics if d.rule_id == "HF-MATH-UNSUPPORTED"]
                self.assertEqual(len(unsupported), 1)

    def test_inline_math_stops_at_backtick_and_newline(self) -> None:
        doc = build_document("Use $HOME or `$USER`\n\nSpan $a\nb$ here.\n")
        p0, p1 = doc.blocks
        assert isinstance(p0, Para) and isinstance(p1, Para)
        self.assertEqual([n for n in p0.inlines if isinstance(n, MathInline)], [])
        self.assertEqual([n for n in p1.inlines if isinstance(n, MathInline)], [])
        self.assertTrue(any(isinstance(n, CodeSpan) and n.text == "$USER" for n in p0.inlines))

    def test_math_inline_block_alt_and_currency_guard(self) -> None:
        src = (
            "Inline $x^2$ and \\(a+b\\) and code `$notmath$` and escaped \\$50 and \\$60.\n\n"
            "Prices: R$100 e R$200, US$50 to US$60, $50–$60, €10 and €20.\n\n"
            "$$\n\\frac{a}{b}\n$$ {alt=\"a divided by b\"}\n\n"
            "$$\n\\sum_{i=1}^n i\n$$\n\n"
            "\\[\n\\sqrt{x}\n\\]\n"
        )
        doc = build_document(src, source_path=Path("math.md"))
        p0 = doc.blocks[0]
        assert isinstance(p0, Para)
        math_inlines = [n for n in p0.inlines if isinstance(n, MathInline)]
        self.assertEqual([m.raw for m in math_inlines], ["x^2", "a+b"])
        code_spans = [n for n in p0.inlines if isinstance(n, CodeSpan)]
        self.assertEqual([c.text for c in code_spans], ["$notmath$"])

        p1 = doc.blocks[1]
        assert isinstance(p1, Para)
        self.assertEqual([n for n in p1.inlines if isinstance(n, MathInline)], [])

        m_blocks = [b for b in doc.blocks if isinstance(b, MathBlock)]
        self.assertEqual(len(m_blocks), 3)
        self.assertTrue(m_blocks[0].alt_explicit)
        self.assertEqual(m_blocks[0].alt, "a divided by b")
        self.assertFalse(m_blocks[1].alt_explicit)
        self.assertIn("sum", m_blocks[1].alt)

        alt_auto = [d for d in doc.diagnostics if d.rule_id == "HF-MATH-ALT-AUTO"]
        self.assertEqual(len(alt_auto), 2)

    def test_math_in_fenced_code_ignored(self) -> None:
        src = "```latex\n$$\\frac{1}{2}$$\n```\n"
        doc = build_document(src)
        self.assertEqual(len(doc.blocks), 1)
        self.assertIsInstance(doc.blocks[0], CodeBlock)
        self.assertEqual(doc.diagnostics, ())

    def test_task_lists_and_figures(self) -> None:
        src = (
            "- [ ] Todo item\n"
            "- [x] Done item\n"
            "- [X] Also done\n"
            "- Regular item\n\n"
            "![Diagram](img/d.png)\n\n"
            "*Figure 1: System view*\n"
        )
        doc = build_document(src)
        lst = doc.blocks[0]
        assert isinstance(lst, ListBlock)
        self.assertEqual([item.checked for item in lst.items], [False, True, True, None])

        fig = doc.blocks[1]
        assert isinstance(fig, Figure)
        self.assertEqual(fig.src, "img/d.png")
        self.assertEqual(fig.alt, "Diagram")
        self.assertTrue(fig.caption_inlines)

    def test_file_uri_link_preserved_and_classified(self) -> None:
        src = "[local](file:///tmp/secret.txt) and [web](https://example.com) and [top](#top)\n"
        doc = build_document(src)
        para = doc.blocks[0]
        assert isinstance(para, Para)
        links = [n for n in para.inlines if isinstance(n, Link)]
        self.assertEqual(
            [(l.href, l.kind) for l in links],
            [
                ("file:///tmp/secret.txt", "file_uri"),
                ("https://example.com", "external"),
                ("#top", "anchor"),
            ],
        )

    def test_table_size_classes_and_is_short(self) -> None:
        def make_table(cols: int, body_rows: int) -> str:
            hdr = "| " + " | ".join(f"C{i}" for i in range(cols)) + " |"
            sep = "| " + " | ".join(":---:" if i == 0 else "---" for i in range(cols)) + " |"
            rows = ["| " + " | ".join(f"v{r}{c}" for c in range(cols)) + " |" for r in range(body_rows)]
            return "\n".join([hdr, sep, *rows]) + "\n"

        cases = [
            (4, 3, "compact", True),
            (5, 6, "med", True),
            (7, 7, "wide", False),
            (9, 2, "xwide", True),
        ]
        for cols, body_rows, expected_cls, expected_short in cases:
            with self.subTest(cols=cols, body_rows=body_rows):
                doc = build_document(make_table(cols, body_rows))
                tbl = doc.blocks[0]
                assert isinstance(tbl, Table)
                self.assertEqual(tbl.size_class, expected_cls)
                self.assertEqual(tbl.is_short, expected_short)
                self.assertEqual(tbl.alignments[0], "center")

    def test_activity_box_grouping(self) -> None:
        preset = Preset(
            schema_version=1,
            slug="test",
            display_name="Test",
            description="",
            extends="",
            engine=EngineSpec(),
            page=PageSpec(),
            typography=TypographySpec(),
            palette={},
            contrast=[],
            callouts=[],
            editorial=EditorialSpec(activity_heading="Activity"),
        )
        src = (
            "# Lesson\n\n"
            "Intro.\n\n"
            "## Activity: Build It\n\n"
            "Step 1.\n\n"
            "### Details\n\n"
            "Sub-step.\n\n"
            "---\n\n"
            "After.\n"
        )
        doc = build_document(src, preset=preset)
        self.assertIsInstance(doc.blocks[0], Para)
        act = doc.blocks[1]
        self.assertIsInstance(act, ActivityBox)
        assert isinstance(act, ActivityBox)
        self.assertEqual(act.title, "Activity: Build It")
        self.assertEqual(len(act.blocks), 3)
        self.assertIsInstance(act.blocks[1], Heading)
        self.assertIsInstance(doc.blocks[2], ThematicBreak)
        self.assertIsInstance(doc.blocks[3], Para)


if __name__ == "__main__":
    unittest.main()
