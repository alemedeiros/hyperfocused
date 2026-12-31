"""Pure-stdlib unit tests for qa.lint (HF-L001..HF-L028) and qa.pdf_audit helpers."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hyperfocused.models import ProjectManifest, Severity
from hyperfocused.parse.ir import (
    ActivityBox,
    CodeBlock,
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
)
from hyperfocused.presets.schema import EditorialSpec, EngineSpec, PageSpec, Preset, TypographySpec
from hyperfocused.qa import lint, pdf_audit


def _make_preset(slug: str = "test-preset", **editorial_kwargs) -> Preset:
    ed_defaults = {"heading_no_skip": True}
    ed_defaults.update(editorial_kwargs)
    return Preset(
        schema_version=1,
        slug=slug,
        display_name=slug,
        description="test preset",
        extends="",
        engine=EngineSpec(),
        page=PageSpec(),
        typography=TypographySpec(),
        palette={},
        contrast=[],
        callouts=[],
        editorial=EditorialSpec(**ed_defaults),
    )


def _make_manifest(root: Path, lint_cfg: dict | None = None) -> ProjectManifest:
    return ProjectManifest(
        schema_version=1,
        root_dir=root,
        slug="test-proj",
        title="Test Project",
        subtitle="",
        author="",
        lang="en",
        baseline_date="2025-01-01",
        output_dir="output",
        assets_dir="assets",
        profiles_dir="profiles",
        documents=[],
        curiosities=[],
        lint=lint_cfg or {},
        render={},
        mermaid_map={},
        callouts=[],
        urls={},
        publish={},
        raw={},
    )


def _rule_ids(report) -> set[str]:
    return {f.rule_id for f in report.findings}


class TestLintHardRules(unittest.TestCase):
    def test_hf_l001_gfm_table_integrity(self) -> None:
        bad_raw = "| Col A || Col B |\n| --- | --- |\n| 1 | 2 | 3 |\n"
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1),))
        rep = lint.lint_document(doc, raw_text=bad_raw)
        self.assertFalse(rep.ok)
        l001 = [f for f in rep.findings if f.rule_id == "HF-L001"]
        self.assertGreaterEqual(len(l001), 2)
        self.assertTrue(all(f.severity == Severity.ERROR for f in l001))

        good_raw = "| Col A | Col B |\n| --- | --- |\n| 1 | 2 |\n"
        rep_ok = lint.lint_document(doc, raw_text=good_raw)
        self.assertNotIn("HF-L001", _rule_ids(rep_ok))

    def test_hf_l002_unbalanced_dollars(self) -> None:
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1),))
        rep_bad = lint.lint_document(doc, raw_text="# T\nPrice is $25 today.\n")
        self.assertIn("HF-L002", _rule_ids(rep_bad))

        rep_double_bad = lint.lint_document(doc, raw_text="# T\n$$\nE = mc^2\n")
        self.assertIn("HF-L002", _rule_ids(rep_double_bad))

        # Escaped currency and code spans MUST NOT trigger
        rep_ok = lint.lint_document(
            doc,
            raw_text="# T\nPrice is \\$25 and code is `$x`.\n```bash\necho $HOME\n```\n",
        )
        self.assertNotIn("HF-L002", _rule_ids(rep_ok))

    def test_hf_l003_mermaid_error_and_allow_downgrade(self) -> None:
        doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                MermaidBlock(diagram_id="d1", raw="graph TD; A-->B;", svg_bytes=None, line=3),
            ),
        )
        rep_err = lint.lint_document(doc)
        self.assertFalse(rep_err.ok)
        l003_err = [f for f in rep_err.findings if f.rule_id == "HF-L003"]
        self.assertEqual(l003_err[0].severity, Severity.ERROR)

        rep_warn = lint.lint_document(doc, allow_raw_mermaid=True)
        self.assertTrue(rep_warn.ok)
        l003_warn = [f for f in rep_warn.findings if f.rule_id == "HF-L003"]
        self.assertEqual(l003_warn[0].severity, Severity.WARNING)

        # Resolved svg_bytes passes even when raw_text is also provided
        doc_ok = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                MermaidBlock(diagram_id="d1", raw="graph TD; A-->B;", svg_bytes=b"<svg/>", line=3),
            ),
        )
        self.assertNotIn("HF-L003", _rule_ids(lint.lint_document(doc_ok)))
        raw_with_resolved = (
            "# T\n\n```mermaid\ngraph TD; A-->B;\n```\n\n"
            "````markdown\n```mermaid\ngraph LR; X-->Y;\n```\n````\n"
        )
        self.assertNotIn("HF-L003", _rule_ids(lint.lint_document(doc_ok, raw_text=raw_with_resolved)))

    def test_hf_l003_empty_svg_bytes_treated_as_raw(self) -> None:
        doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                MermaidBlock(diagram_id="d1", raw="graph TD; A-->B;", svg_bytes=b"", line=3),
            ),
        )
        rep_warn = lint.lint_document(doc, allow_raw_mermaid=True)
        self.assertTrue(rep_warn.ok)
        l003_warn = [f for f in rep_warn.findings if f.rule_id == "HF-L003"]
        self.assertEqual(len(l003_warn), 1)
        self.assertEqual(l003_warn[0].severity, Severity.WARNING)

        rep_strict = lint.lint_document(doc, allow_raw_mermaid=True, strict=True)
        self.assertFalse(rep_strict.ok)
        l003_strict = [f for f in rep_strict.findings if f.rule_id == "HF-L003"]
        self.assertEqual(len(l003_strict), 1)
        self.assertEqual(l003_strict[0].severity, Severity.WARNING)

        rep_err = lint.lint_document(doc, allow_raw_mermaid=False)
        self.assertFalse(rep_err.ok)
        l003_err = [f for f in rep_err.findings if f.rule_id == "HF-L003"]
        self.assertEqual(len(l003_err), 1)
        self.assertEqual(l003_err[0].severity, Severity.ERROR)

        # End-to-end raw text (exercises parse/mermaid.py allow_raw -> svg_bytes=b"")
        raw = "# T\n\n```mermaid\ngraph TD; A-->B;\n```\n"
        rep_raw = lint.lint_raw_text(raw, allow_raw_mermaid=True, strict=True)
        self.assertFalse(rep_raw.ok)
        l003_raw = [f for f in rep_raw.findings if f.rule_id == "HF-L003"]
        self.assertEqual(len(l003_raw), 1)
        self.assertEqual(l003_raw[0].severity, Severity.WARNING)

    def test_hf_l004_banned_urls_substring_and_regex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = _make_manifest(
                Path(tmp),
                {"banned_urls": ["deprecated.example", r"re:^https://legacy-[0-9]+\.example/"]},
            )
            doc = Document(
                meta={},
                title="T",
                blocks=(
                    Heading(1, (Text("T"),), "T", 1),
                    Para(
                        (
                            Link("https://deprecated.example/doc", "", (Text("old"),)),
                            Text(" "),
                            Link("https://legacy-42.example/page", "", (Text("old2"),)),
                        ),
                        line=2,
                    ),
                ),
            )
            rep = lint.lint_document(doc, manifest=manifest)
            self.assertFalse(rep.ok)
            l004 = [f for f in rep.findings if f.rule_id == "HF-L004"]
            self.assertEqual(len(l004), 2)

    def test_hf_l005_links_images_anchors_and_file_uri(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "other.md"
            target.write_text("line1\nline2\nline3\n", encoding="utf-8")
            img = root / "ok.png"
            img.write_bytes(b"png")

            file_uri = "file" + "://" + "/tmp/forbidden.md"
            doc = Document(
                meta={},
                title="T",
                source_path=root / "doc.md",
                blocks=(
                    Heading(1, (Text("T"),), "T", 1),
                    Para(
                        (
                            Link(file_uri, "", (Text("bad"),)),
                            Link("missing.md", "", (Text("miss"),)),
                            Link("other.md#L1-L99", "", (Text("oob"),)),
                            Link("other.md#L1-L2", "", (Text("ok"),)),
                            ImageInline("missing.png", "broken"),
                            ImageInline("ok.png", "good"),
                        ),
                        line=2,
                    ),
                    Figure("also-missing.svg", "missing fig", (), line=4),
                ),
            )
            rep = lint.lint_document(doc)
            self.assertFalse(rep.ok)
            l005 = [f for f in rep.findings if f.rule_id == "HF-L005"]
            # file://, missing.md, #L1-L99, missing.png, also-missing.svg
            self.assertEqual(len(l005), 5)

    def test_hf_l006_pii_scan_dynamic_strings(self) -> None:
        # Build all PII-like test payloads dynamically so no literal PII sits in repo source
        fake_path = "/" + "Users" + "/" + "someone" + "/secret.txt"
        fake_uri = "file" + "://" + fake_path
        fake_email = "person" + "@" + "corp-internal" + ".test"
        fake_token = "sk-" + ("a" * 24)
        fake_drive = "https://" + "docs.google.com" + "/document/d/" + ("1" + "AbCdEf" * 5)
        uuid_parts = ("12345678", "1234", "4234", "8234", "123456789012")
        fake_uuid = "-".join(uuid_parts)
        with tempfile.TemporaryDirectory() as tmp:
            manifest = _make_manifest(Path(tmp), {"extra_pii_patterns": [r"CUSTOM_\d+"]})
            doc = Document(
                meta={},
                title="T",
                blocks=(
                    Heading(1, (Text("T"),), "T", 1),
                    Para(
                        (Text(f"Path {fake_path} uri {fake_uri} mail {fake_email} tok {fake_token} CUSTOM_42"),),
                        line=2,
                    ),
                    Para((Text(f"Drive {fake_drive} id {fake_uuid}"),), line=3),
                ),
            )
            rep = lint.lint_document(doc, manifest=manifest)
        self.assertFalse(rep.ok)
        l006 = [f for f in rep.findings if f.rule_id == "HF-L006"]
        self.assertGreaterEqual(len(l006), 7)
        # Token secret value must be redacted in context
        self.assertFalse(any(fake_token in f.context for f in l006))

        # Core rules remain ERROR; advisory rules (UUID, DRIVE) emit WARNING
        for rule in ("HF-PII-PATH", "HF-PII-URI", "HF-PII-EMAIL", "HF-PII-TOKEN", "HF-PII-EXTRA"):
            matched = [f for f in l006 if rule in f.message]
            self.assertTrue(matched, f"missing {rule} in {l006}")
            self.assertTrue(all(f.severity == Severity.ERROR for f in matched))
        for rule in ("HF-PII-UUID", "HF-PII-DRIVE"):
            matched = [f for f in l006 if rule in f.message]
            self.assertTrue(matched, f"missing {rule} in {l006}")
            self.assertTrue(all(f.severity == Severity.WARNING for f in matched))

        # Advisory-only document (UUID + Drive URL) stays non-blocking (ok=True)
        adv_doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text(f"Drive {fake_drive} id {fake_uuid}"),), line=2),
            ),
        )
        adv_rep = lint.lint_document(adv_doc)
        self.assertTrue(adv_rep.ok)
        adv_l006 = [f for f in adv_rep.findings if f.rule_id == "HF-L006"]
        self.assertEqual(len(adv_l006), 2)
        self.assertTrue(all(f.severity == Severity.WARNING for f in adv_l006))

    def test_hf_l007_required_tokens_and_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = _make_manifest(Path(tmp), {"required_tokens": ["MANDATORY_MARKER"]})
            preset = _make_preset(require_sections=["References"])
            doc = Document(
                meta={},
                title="Guide",
                blocks=(Heading(1, (Text("Guide"),), "Guide", 1), Para((Text("Hello"),), 2)),
            )
            rep = lint.lint_document(doc, preset=preset, manifest=manifest)
            self.assertFalse(rep.ok)
            l007 = [f for f in rep.findings if f.rule_id == "HF-L007"]
            self.assertEqual(len(l007), 2)

            doc_ok = Document(
                meta={},
                title="Guide",
                blocks=(
                    Heading(1, (Text("Guide"),), "Guide", 1),
                    Para((Text("Contains MANDATORY_MARKER"),), 2),
                    Heading(2, (Text("References"),), "References", 3),
                ),
            )
            self.assertNotIn("HF-L007", _rule_ids(lint.lint_document(doc_ok, preset=preset, manifest=manifest)))

    def test_hf_l008_heading_skip_and_typst_ua1_override(self) -> None:
        doc_skip = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("Top"),), "Top", 1),
                Heading(3, (Text("Jump"),), "Jump", 3),
            ),
        )
        # Even when preset sets heading_no_skip=False, typst + ua-1 forces HF-L008
        preset_lax = _make_preset(heading_no_skip=False)
        self.assertNotIn("HF-L008", _rule_ids(lint.lint_document(doc_skip, preset=preset_lax)))
        rep_ua1 = lint.lint_document(
            doc_skip,
            preset=preset_lax,
            resolved_engine="typst",
            resolved_pdf_standard="ua-1",
        )
        self.assertFalse(rep_ua1.ok)
        self.assertIn("HF-L008", _rule_ids(rep_ua1))

        # Popped leading H1 in doc.title: H2+ is valid (1 -> 2), H3+ is a skip (1 -> 3)
        doc_title_h2 = Document(
            meta={},
            title="T",
            blocks=(
                Heading(2, (Text("Sub"),), "Sub", 3),
                Heading(3, (Text("Detail"),), "Detail", 5),
            ),
        )
        self.assertNotIn("HF-L008", _rule_ids(lint.lint_document(doc_title_h2, preset=_make_preset(heading_no_skip=True))))
        self.assertNotIn(
            "HF-L008",
            _rule_ids(
                lint.lint_document(
                    doc_title_h2,
                    preset=preset_lax,
                    resolved_engine="typst",
                    resolved_pdf_standard="ua-1",
                )
            ),
        )

        doc_title_h3 = Document(
            meta={},
            title="T",
            blocks=(Heading(3, (Text("Skipped"),), "Skipped", 3),),
        )
        rep_title_skip = lint.lint_document(doc_title_h3, preset=_make_preset(heading_no_skip=True))
        self.assertFalse(rep_title_skip.ok)
        l008_skip = [f for f in rep_title_skip.findings if f.rule_id == "HF-L008"]
        self.assertEqual(len(l008_skip), 1)
        self.assertIn("H1 -> H3", l008_skip[0].message)

        # Empty (or whitespace-only) doc.title + H2 first MUST fail HF-L008
        for empty_title in ("", "   "):
            doc_h2_first = Document(
                meta={},
                title=empty_title,
                blocks=(Heading(2, (Text("Sub"),), "Sub", 1),),
            )
            rep_start = lint.lint_document(doc_h2_first, preset=_make_preset(heading_no_skip=True))
            self.assertFalse(rep_start.ok)
            l008_start = [f for f in rep_start.findings if f.rule_id == "HF-L008"]
            self.assertEqual(len(l008_start), 1)
            self.assertIn("must start at H1, found H2", l008_start[0].message)

    def test_hf_l008_raw_text_and_fallback_heading_hierarchy(self) -> None:
        preset = _make_preset(heading_no_skip=True)
        cases = [
            ("# Title\n\n## Section\n\n### Subsection\n", False, ""),
            ("# Title\n\n### Skipped\n", True, "H1 -> H3"),
            ("## Section\n", True, "must start at H1, found H2"),
            ("## First\n\n# Later\n", True, "must start at H1, found H2"),
        ]
        # Default path (build_document when markdown-it-py is installed, else fallback)
        for raw, expect_fail, needle in cases:
            with self.subTest(mode="default", raw=raw):
                rep = lint.lint_raw_text(
                    raw,
                    preset=preset,
                    resolved_engine="typst",
                    resolved_pdf_standard="ua-1",
                )
                l008 = [f for f in rep.findings if f.rule_id == "HF-L008"]
                if expect_fail:
                    self.assertFalse(rep.ok)
                    self.assertEqual(len(l008), 1)
                    self.assertIn(needle, l008[0].message)
                else:
                    self.assertEqual(l008, [])
                    self.assertTrue(rep.ok)

        # Forced stdlib fallback path (_minimal_doc_from_raw)
        with mock.patch("hyperfocused.parse.markdown.build_document", side_effect=ImportError("no md")):
            for raw, expect_fail, needle in cases:
                with self.subTest(mode="fallback", raw=raw):
                    rep = lint.lint_raw_text(
                        raw,
                        preset=preset,
                        resolved_engine="typst",
                        resolved_pdf_standard="ua-1",
                    )
                    l008 = [f for f in rep.findings if f.rule_id == "HF-L008"]
                    if expect_fail:
                        self.assertFalse(rep.ok)
                        self.assertEqual(len(l008), 1)
                        self.assertIn(needle, l008[0].message)
                    else:
                        self.assertEqual(l008, [])
                        self.assertTrue(rep.ok)

    def test_hf_l009_no_italics(self) -> None:
        preset = _make_preset("accessible-ear-first", no_italics=True)
        doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text("Normal "), Emph((Text("italic"),))), line=2),
            ),
        )
        rep = lint.lint_document(doc, preset=preset)
        self.assertFalse(rep.ok)
        self.assertIn("HF-L009", _rule_ids(rep))

    def test_hf_l010_atvd_required_and_submarkers(self) -> None:
        preset = _make_preset("accessible-ear-first", atvd_required=True)
        doc_missing = Document(
            meta={},
            title="T",
            blocks=(Heading(1, (Text("T"),), "T", 1), Para((Text("Just prose."),), 2)),
        )
        self.assertIn("HF-L010", _rule_ids(lint.lint_document(doc_missing, preset=preset)))

        doc_partial = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Heading(2, (Text("Audio-Tactile Visual Description"),), "Audio-Tactile Visual Description", 2),
                Para((Text("Overview: a chart."),), 3),
            ),
        )
        rep_partial = lint.lint_document(doc_partial, preset=preset)
        self.assertIn("HF-L010", _rule_ids(rep_partial))
        self.assertIn("Values", rep_partial.findings[0].message)
        self.assertIn("Presentation", rep_partial.findings[0].message)

        doc_before_marker = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text("Overview values presentation appear before the marker."),), 2),
                Heading(2, (Text("Audio-Tactile Visual Description"),), "Audio-Tactile Visual Description", 3),
                Para((Text("No sub-markers here."),), 4),
            ),
        )
        self.assertIn("HF-L010", _rule_ids(lint.lint_document(doc_before_marker, preset=preset)))

        doc_ok = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Heading(2, (Text("Audio-Tactile Visual Description"),), "Audio-Tactile Visual Description", 2),
                Para((Text("Overview: bar chart. Values: 10 and 20. Presentation: vertical bars."),), 3),
            ),
        )
        self.assertNotIn("HF-L010", _rule_ids(lint.lint_document(doc_ok, preset=preset)))

    def test_hf_l011_forbid_math_allows_escaped_currency(self) -> None:
        preset = _make_preset("dyslexia-zine", forbid=["math"])
        doc_currency = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text("Budget is $25 total."),), 2),
            ),
        )
        rep_curr = lint.lint_document(doc_currency, preset=preset, raw_text="# T\nBudget is \\$25 total.\n")
        self.assertNotIn("HF-L011", _rule_ids(rep_curr))
        self.assertNotIn("HF-L002", _rule_ids(rep_curr))

        doc_math = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((MathInline("x^2"),), 2),
                MathBlock("a+b", line=3),
            ),
        )
        rep_math = lint.lint_document(doc_math, preset=preset)
        self.assertFalse(rep_math.ok)
        self.assertEqual(len([f for f in rep_math.findings if f.rule_id == "HF-L011"]), 2)

    def test_hf_l012_ban_audit_tokens(self) -> None:
        preset = _make_preset(ban_audit_tokens=True)
        doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text("Status: DEAD_LINK and UNVERIFIED_BLOCKED."),), 2),
                CodeBlock("text", "DEAD_LINK inside code block", 3),
            ),
        )
        rep = lint.lint_document(doc, preset=preset)
        self.assertFalse(rep.ok)
        self.assertEqual(len([f for f in rep.findings if f.rule_id == "HF-L012"]), 2)

        rep_allowed = lint.lint_document(doc, preset=preset, allow_audit_tokens=True)
        self.assertNotIn("HF-L012", _rule_ids(rep_allowed))


class TestLintWarningRules(unittest.TestCase):
    def test_hf_l020_word_budget(self) -> None:
        preset = _make_preset(words_min=10, words_max=20)
        doc_short = Document(meta={}, title="T", blocks=(Para((Text("too short"),), 1),))
        rep_short = lint.lint_document(doc_short, preset=preset)
        self.assertTrue(rep_short.ok)
        self.assertIn("HF-L020", _rule_ids(rep_short))
        self.assertFalse(lint.lint_document(doc_short, preset=preset, strict=True).ok)

        doc_long = Document(meta={}, title="T", blocks=(Para((Text(" ".join(["word"] * 25)),), 1),))
        self.assertIn("HF-L020", _rule_ids(lint.lint_document(doc_long, preset=preset)))

    def test_hf_l021_paragraph_caps(self) -> None:
        preset = _make_preset(max_para_words=10, max_para_lines=2)
        long_para = " ".join(["sentence"] * 30)
        doc = Document(meta={}, title="T", blocks=(Para((Text(long_para),), 1),))
        rep = lint.lint_document(doc, preset=preset)
        self.assertTrue(rep.ok)
        self.assertEqual(len([f for f in rep.findings if f.rule_id == "HF-L021"]), 2)

    def test_hf_l022_table_col_cap(self) -> None:
        preset = _make_preset("dyslexia-zine", max_table_cols_warn=3)
        tbl = Table(
            headers=((Text("A"),), (Text("B"),), (Text("C"),), (Text("D"),)),
            alignments=("left", "left", "left", "left"),
            rows=(((Text("1"),), (Text("2"),), (Text("3"),), (Text("4"),)),),
            line=2,
        )
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1), tbl))
        rep = lint.lint_document(doc, preset=preset)
        self.assertIn("HF-L022", _rule_ids(rep))

    def test_hf_l023_bullet_bold_anchor(self) -> None:
        preset = _make_preset("dyslexia-zine", bold_anchor_min_words=8)
        lst = ListBlock(
            ordered=False,
            start=1,
            items=(
                ListItem(None, (Para((Text("This bullet has way more than eight words without anchor"),), 2),), 2),
                ListItem(None, (Para((Strong((Text("Anchored:"),)), Text(" this bullet has more than eight words total")),), 3), 3),
                ListItem(None, (Para((Text("Short bullet ok"),), 4),), 4),
            ),
            line=2,
        )
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1), lst))
        rep = lint.lint_document(doc, preset=preset)
        self.assertEqual(len([f for f in rep.findings if f.rule_id == "HF-L023"]), 1)

    def test_hf_l024_spatial_color_only(self) -> None:
        preset = _make_preset(no_spatial_color_only=True)
        doc = Document(
            meta={},
            title="T",
            blocks=(
                Heading(1, (Text("T"),), "T", 1),
                Para((Text("As shown on the left, click in the red box."),), 2),
            ),
        )
        rep = lint.lint_document(doc, preset=preset)
        self.assertIn("HF-L024", _rule_ids(rep))

    def test_hf_l025_sentence_length_and_mean(self) -> None:
        preset = _make_preset(
            sentence_len_warn=40,
            sentence_len_mean_min=15.0,
            sentence_len_mean_max=25.0,
        )
        long_sent = " ".join(["word"] * 45) + "."
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1), Para((Text(long_sent),), 2)))
        rep = lint.lint_document(doc, preset=preset)
        l025 = [f for f in rep.findings if f.rule_id == "HF-L025"]
        self.assertEqual(len(l025), 2)  # individual >40w + mean outside [15,25]

    def test_hf_l026_kids_hazard_box(self) -> None:
        preset = _make_preset("kids", kids_hazard_check=True, activity_heading="Try It Yourself!")
        box = ActivityBox(
            title="Try It Yourself!",
            blocks=(
                Para((Text("Plug into a wall outlet with 120V mains and use solder carefully."),), 3),
                ListBlock(False, 1, (ListItem(None, (Para((Text("Avoid open flame and bleach."),), 4),), 4),), 4),
            ),
            line=2,
        )
        doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1), box))
        rep = lint.lint_document(doc, preset=preset)
        l026 = [f for f in rep.findings if f.rule_id == "HF-L026"]
        self.assertGreaterEqual(len(l026), 5)
        self.assertTrue(all("HF-L-KIDS-HAZARD" in f.context for f in l026))

    def test_hf_l026_kids_hazard_plurals(self) -> None:
        preset = _make_preset("kids", kids_hazard_check=True, activity_heading="Try It Yourself!")
        cases = (
            "Do not touch a wall outlet.",
            "Hum from wall outlets cancels out.",
            "Keep scalpels stored safely.",
            "Never hand kids utility knives.",
            "Store battery acids away.",
            "Avoid lithium-ion punctures.",
            "Stay clear of open flames.",
        )
        for sentence in cases:
            with self.subTest(sentence=sentence):
                box = ActivityBox(
                    title="Try It Yourself!",
                    blocks=(Para((Text(sentence),), 3),),
                    line=2,
                )
                doc = Document(meta={}, title="T", blocks=(Heading(1, (Text("T"),), "T", 1), box))
                rep = lint.lint_document(doc, preset=preset)
                l026 = [f for f in rep.findings if f.rule_id == "HF-L026"]
                self.assertEqual(len(l026), 1)
                self.assertIn("HF-L-KIDS-HAZARD", l026[0].context)

    def test_run_manifest_resolves_document_and_edition_presets_and_cli_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles_dir = root / "profiles"
            profiles_dir.mkdir()
            (profiles_dir / "lax-typst.toml").write_text(
                'schema_version = 1\n'
                'slug = "lax-typst"\n'
                'display_name = "Lax Typst"\n'
                'description = "Test profile with heading_no_skip disabled."\n'
                'extends = "base"\n\n'
                '[editorial]\n'
                'heading_no_skip = false\n',
                encoding="utf-8",
            )

            core_md = root / "core.md"
            core_md.write_text("# Core Guide\n\nAudit status: DEAD_LINK.\n", encoding="utf-8")

            ear_dir = root / "curiosities" / "04-ear-first"
            ear_dir.mkdir(parents=True)
            ear_md1 = ear_dir / "ch1.md"
            ear_md1.write_text(
                "# Chapter One\n\n### Skipped\n\nContains *italic* text and $x^2$.\n",
                encoding="utf-8",
            )
            ear_md2 = ear_dir / "ch2.md"
            ear_md2.write_text(
                "# Chapter Two\n\nContains *another italic* phrase.\n",
                encoding="utf-8",
            )

            lax_dir = root / "curiosities" / "05-lax"
            lax_dir.mkdir(parents=True)
            lax_md = lax_dir / "lax.md"
            lax_md.write_text("# Lax\n\n### Skipped Heading\n", encoding="utf-8")

            manifest_path = root / "hyperfocused.toml"
            manifest_path.write_text(
                'schema_version = 1\n\n'
                '[project]\n'
                'slug = "stress-proj"\n'
                'title = "Stress Test"\n'
                'lang = "en"\n\n'
                '[render]\n'
                'pdf_standard = "ua-1"\n\n'
                '[[documents]]\n'
                'path = "core.md"\n'
                'preset = "technical-guide"\n\n'
                '[[curiosities]]\n'
                'id = "ear"\n'
                'title = "Ear First"\n'
                'preset = "accessible-ear-first"\n'
                'source_dir = "curiosities/04-ear-first"\n\n'
                '[[curiosities]]\n'
                'id = "lax"\n'
                'title = "Lax"\n'
                'preset = "lax-typst"\n'
                'engine = "typst"\n'
                'source_dir = "curiosities/05-lax"\n',
                encoding="utf-8",
            )

            def _run_lint(
                paths: list[Path],
                *,
                preset: str = "",
                engine: str = "",
                pdf_standard: str = "",
            ) -> tuple[int, dict]:
                ns = argparse.Namespace(
                    paths=[str(p) for p in paths],
                    preset=preset,
                    manifest=str(manifest_path),
                    strict=False,
                    strict_external=False,
                    allow_raw_mermaid=False,
                    allow_audit_tokens=False,
                    engine=engine,
                    pdf_standard=pdf_standard,
                    vale_config="",
                    json=True,
                )
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = lint.run(ns)
                return rc, json.loads(buf.getvalue())

            # 1) Manifest auto-resolution + preset caching across multiple edition files
            real_load = lint.load_preset
            with mock.patch("hyperfocused.qa.lint.load_preset", wraps=real_load) as spy_load:
                rc, payload = _run_lint([core_md, ear_md1, ear_md2, lax_md])
            self.assertEqual(rc, 1)
            self.assertFalse(payload["ok"])
            self.assertEqual(spy_load.call_count, 3)

            by_file = {
                Path(f["path"]).name: set()
                for f in payload["findings"]
            }
            for f in payload["findings"]:
                by_file[Path(f["path"]).name].add(f["rule_id"])

            self.assertIn("HF-L012", by_file["core.md"])
            self.assertTrue({"HF-L008", "HF-L009", "HF-L010"}.issubset(by_file["ch1.md"]))
            self.assertTrue({"HF-L009", "HF-L010"}.issubset(by_file["ch2.md"]))
            # lax-typst has heading_no_skip=false, so HF-L008 fires only via resolved typst + ua-1
            self.assertIn("HF-L008", by_file["lax.md"])

            # 2) Explicit CLI --preset overrides manifest edition preset
            rc_ovr, payload_ovr = _run_lint([ear_md1], preset="dyslexia-zine")
            self.assertEqual(rc_ovr, 1)
            ovr_rules = {f["rule_id"] for f in payload_ovr["findings"]}
            self.assertNotIn("HF-L009", ovr_rules)
            self.assertNotIn("HF-L010", ovr_rules)
            self.assertIn("HF-L011", ovr_rules)

            # 3) Explicit CLI --engine chrome overrides manifest typst ua-1 heading enforcement
            rc_eng, payload_eng = _run_lint([lax_md], engine="chrome")
            self.assertEqual(rc_eng, 0)
            self.assertNotIn("HF-L008", {f["rule_id"] for f in payload_eng["findings"]})

    def test_hf_l027_executive_brief_kpis_and_matrix(self) -> None:
        preset = _make_preset("executive-brief", max_kpis=2, max_matrix_dim=3)
        kpi_table = Table(
            headers=((Text("KPI"),), (Text("Value"),)),
            alignments=("left", "right"),
            rows=(
                ((Text("Revenue"),), (Text("10"),)),
                ((Text("Margin"),), (Text("20"),)),
                ((Text("Churn"),), (Text("5"),)),
            ),
            line=2,
        )
        big_matrix = Table(
            headers=((Text("C1"),), (Text("C2"),), (Text("C3"),), (Text("C4"),)),
            alignments=("left", "left", "left", "left"),
            rows=(
                ((Text("a"),), (Text("b"),), (Text("c"),), (Text("d"),)),
                ((Text("e"),), (Text("f"),), (Text("g"),), (Text("h"),)),
            ),
            line=8,
        )
        doc = Document(
            meta={},
            title="Exec",
            blocks=(Heading(1, (Text("Exec"),), "Exec", 1), kpi_table, big_matrix),
        )
        rep = lint.lint_document(doc, preset=preset)
        l027 = [f for f in rep.findings if f.rule_id == "HF-L027"]
        self.assertEqual(len(l027), 2)

    def test_hf_l028_missing_vale_strict_external(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp) / "doc.md"
            md.write_text("# Hello\n\nBody text.\n", encoding="utf-8")
            cfg = Path(tmp) / ".vale.ini"
            cfg.write_text("StylesPath = styles\n", encoding="utf-8")
            with mock.patch("hyperfocused.qa.lint.shutil.which", return_value=None):
                rep_soft = lint.lint_raw_text(
                    md.read_text(encoding="utf-8"),
                    source_path=md,
                    vale_config=cfg,
                    strict_external=False,
                )
                self.assertTrue(rep_soft.ok)
                self.assertIn("HF-L028", _rule_ids(rep_soft))
                rep_hard = lint.lint_raw_text(
                    md.read_text(encoding="utf-8"),
                    source_path=md,
                    vale_config=cfg,
                    strict_external=True,
                )
                self.assertFalse(rep_hard.ok)
                self.assertTrue(rep_hard.metrics["external_failed"])

    def test_lint_raw_text_stdlib_fallback(self) -> None:
        rep = lint.lint_raw_text("# Title\n\nClean prose here.\n")
        self.assertTrue(rep.ok)
        self.assertEqual(rep.tool, "lint")
        self.assertGreaterEqual(rep.metrics["word_count"], 4)

    def test_lint_raw_text_catches_mermaid_resolution_error_as_hf_l003(self) -> None:
        from hyperfocused.models import Finding
        from hyperfocused.parse.mermaid import MermaidResolutionError

        raw = "# Title\n\n```mermaid\ngraph TD; A-->B;\n```\n"
        err = MermaidResolutionError(
            "Unresolved mermaid diagram",
            finding=Finding(
                rule_id="HF-MERMAID-UNRESOLVED",
                severity=Severity.ERROR,
                message="Unresolved mermaid diagram",
                path="doc.md",
                line=3,
                context="d1",
            ),
        )
        with mock.patch("hyperfocused.parse.markdown.build_document", side_effect=err):
            rep = lint.lint_raw_text(raw, source_path=Path("doc.md"), allow_raw_mermaid=False)
        self.assertFalse(rep.ok)
        l003 = [f for f in rep.findings if f.rule_id == "HF-L003"]
        self.assertEqual(len(l003), 1)
        self.assertEqual(l003[0].severity, Severity.ERROR)
        self.assertEqual(l003[0].line, 3)
        self.assertIn("Unresolved mermaid diagram", l003[0].message)
        self.assertGreaterEqual(rep.metrics["error_count"], 1)


class TestPdfAuditHelpers(unittest.TestCase):
    def test_normalize_pdf_title_variants(self) -> None:
        self.assertEqual(pdf_audit._normalize_pdf_title(None), "")
        self.assertEqual(pdf_audit._normalize_pdf_title("  Hello  "), "Hello")
        self.assertEqual(pdf_audit._normalize_pdf_title(["", "List Title"]), "List Title")
        self.assertEqual(
            pdf_audit._normalize_pdf_title({"x-default": "PDF 2.0 Title", "en": "Other"}),
            "PDF 2.0 Title",
        )
        self.assertEqual(pdf_audit._normalize_pdf_title({"fr": "Titre"}), "Titre")

    def test_extract_xmp_pdfuaid_part(self) -> None:
        # PDF/A-1b (pdfaid:part="1") MUST NOT satisfy PDF/UA-1 namespace check
        xmp_pdfa_only = (
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            b'<rdf:Description xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" pdfaid:part="1"/>'
            b"</rdf:RDF></x:xmpmeta>"
        )
        self.assertEqual(
            pdf_audit._extract_xmp_value(xmp_pdfa_only, "part", namespace_uri=pdf_audit.PDFUA_NS),
            "",
        )

        # pdfaid:part="2" before pdfuaid:part="1" MUST still extract "1"
        xmp_both = (
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            b'<rdf:Description xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" '
            b'xmlns:pdfuaid="http://www.aiim.org/pdfua/ns/id/" '
            b'pdfaid:part="2" pdfuaid:part="1"/>'
            b"</rdf:RDF></x:xmpmeta>"
        )
        self.assertEqual(
            pdf_audit._extract_xmp_value(xmp_both, "part", namespace_uri=pdf_audit.PDFUA_NS),
            "1",
        )

    def test_reused_xobject_image_counted_per_page(self) -> None:
        class _Ref:
            def __init__(self, idnum: int, obj: dict) -> None:
                self.idnum = idnum
                self.generation = 0
                self._obj = obj

            def get_object(self) -> dict:
                return self._obj

        shared_img_ref = _Ref(10, {"/Subtype": "/Image"})
        res = {"/XObject": {"/Im0": shared_img_ref}}
        global_streams: set[tuple[int, int]] = set()
        fonts: dict[str, dict] = {}
        global_imgs: set = set()
        streams: list[bytes] = []
        used = [0]

        p1_imgs: set = set()
        pdf_audit._inspect_resources(
            res,
            page_visited_xobj=set(),
            global_stream_visited=global_streams,
            fonts_out=fonts,
            images_out=global_imgs,
            page_images_out=p1_imgs,
            content_streams_out=streams,
            stream_bytes_used=used,
            depth=0,
        )
        p2_imgs: set = set()
        pdf_audit._inspect_resources(
            res,
            page_visited_xobj=set(),
            global_stream_visited=global_streams,
            fonts_out=fonts,
            images_out=global_imgs,
            page_images_out=p2_imgs,
            content_streams_out=streams,
            stream_bytes_used=used,
            depth=0,
        )
        self.assertEqual(len(global_imgs), 1)
        self.assertEqual(len(p1_imgs), 1)
        self.assertEqual(len(p2_imgs), 1)

    def test_outlines_top_level_and_orphan_cover_skip_and_source_fences(self) -> None:
        class _FakeReader:
            def __init__(self) -> None:
                self.outline = [
                    ("Ch1", 0),
                    [("Sec1.1", 1)],
                    ("Ch2", 2),
                ]

            def get_destination_page_number(self, item):
                return item[1]

        count, starts = pdf_audit._count_and_collect_outlines(_FakeReader())
        self.assertEqual(count, 3)
        self.assertEqual(starts, [1, 3])

        # Cover page (1) must be skipped in multi-page orphan check
        pages = [
            {"page": 1, "non_ws_chars": 20, "images": 0, "is_toc": False},
            {"page": 2, "non_ws_chars": 1500, "images": 0, "is_toc": False},
            {"page": 3, "non_ws_chars": 1400, "images": 0, "is_toc": False},
        ]
        self.assertEqual(
            len(pdf_audit._audit_orphan_pages(pages, {1, 3}, booklet=True)),
            0,
        )

        # Fenced code blocks must not produce fake parity headings
        src = "# Real Title\n\n```bash\n# shell comment\n```\n\n## Sub\n"
        self.assertEqual(pdf_audit._extract_source_headings(src), ["Real Title", "Sub"])

    def test_colorspace_extractor_multi_space(self) -> None:
        stream = b"q 0.1 0.2 0.3 rg 0 0 0 1 k /DeviceCMYK cs 0 0 0 1 scn 0.5 g Q"
        info = pdf_audit._extract_colorspace_info(stream)
        self.assertIn("DeviceRGB", info["colorspaces"])
        self.assertIn("DeviceCMYK", info["colorspaces"])
        self.assertIn("DeviceGray", info["colorspaces"])
        self.assertIn("K:100", info["cmyk_samples"])
        self.assertEqual(info["rgb_ops"], 1)
        self.assertEqual(info["cmyk_ops"], 1)
        self.assertEqual(info["gray_ops"], 1)
        self.assertEqual(info["scn_ops"], 1)

    def test_text_leaks_and_booklet_nav_bleed(self) -> None:
        leaked = "Raw [!NOTE] R\\$ 10 $$x$$ ```py\n| --- | --- |\n# H\n![img] <div> \ufffd Previous Chapter"
        findings = pdf_audit._check_text_leaks(leaked, booklet=True)
        ids = {f.rule_id for f in findings}
        self.assertTrue(
            {
                "HF-PDF-LEAK-ALERT",
                "HF-PDF-LEAK-DOLLAR",
                "HF-PDF-LEAK-MATH",
                "HF-PDF-LEAK-FENCE",
                "HF-PDF-LEAK-TABLE",
                "HF-PDF-LEAK-HEADING",
                "HF-PDF-LEAK-IMAGE",
                "HF-PDF-LEAK-HTML",
                "HF-PDF-LEAK-REPLACEMENT",
                "HF-PDF-NAV-BLEED",
            }.issubset(ids)
        )

    def test_orphan_heuristic_two_page_and_image_exempt(self) -> None:
        # 2-page doc with tiny trailing page and 0 images -> orphan warn
        pages_orphan = [
            {"page": 1, "non_ws_chars": 1500, "images": 0, "is_toc": False},
            {"page": 2, "non_ws_chars": 50, "images": 0, "is_toc": False},
        ]
        self.assertEqual(len(pdf_audit._audit_orphan_pages(pages_orphan, set())), 1)

        # Same 2-page doc with image -> exempt
        pages_img = [
            {"page": 1, "non_ws_chars": 1500, "images": 0, "is_toc": False},
            {"page": 2, "non_ws_chars": 50, "images": 1, "is_toc": False},
        ]
        self.assertEqual(len(pdf_audit._audit_orphan_pages(pages_img, set())), 0)

        # 1-page doc -> skipped
        self.assertEqual(
            len(pdf_audit._audit_orphan_pages([pages_orphan[1]], set())),
            0,
        )

    def test_normalize_heading(self) -> None:
        self.assertEqual(
            pdf_audit._normalize_heading("Chapter 2: **Core** `Concepts`"),
            "core concepts",
        )
        self.assertEqual(pdf_audit._normalize_heading("1.2.3 Setup [Guide](a.md)"), "setup guide")


if __name__ == "__main__":
    unittest.main()
