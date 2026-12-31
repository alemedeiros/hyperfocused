"""Unit tests for HF-PDF-LEAK-HTML source code-block allowlisting in pdf_audit."""

from __future__ import annotations

import tempfile
import unittest
from collections import Counter
from pathlib import Path

from hyperfocused.models import Severity
from hyperfocused.qa.pdf_audit import (
    _check_text_leaks,
    _extract_source_code_leak_tokens,
    audit_pdf,
)
from tests._support import skip_unless_module


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_text_pdf(path: Path, lines: list[str]) -> None:
    """Create a minimal strict-valid single-page PDF containing the given text lines."""
    from pypdf import PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
    )

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )

    ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
    for i, line in enumerate(lines):
        escaped = _pdf_escape(line)
        ops.append(f"({escaped}) Tj" if i == 0 else f"T* ({escaped}) Tj")
    ops.append("ET")

    stream = DecodedStreamObject()
    stream.set_data("\n".join(ops).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)

    with path.open("wb") as fh:
        writer.write(fh)


class TestExtractSourceCodeLeakTokens(unittest.TestCase):
    def test_counts_fenced_tilde_and_inline_code_only(self) -> None:
        src = (
            "# Title\n\n"
            "Prose mentions undefined and NaN outside code.\n\n"
            "```ts\n"
            "if (oldest !== undefined) {\n"
            "  return NaN;\n"
            "}\n"
            "```\n\n"
            "~~~html\n"
            "<div>ok</div>\n"
            "~~~\n\n"
            "Inline `undefined` and ``<script>`` and ```NaN```.\n"
        )
        counts = _extract_source_code_leak_tokens(src)
        self.assertEqual(
            counts,
            Counter({"undefined": 2, "nan": 2, "<div": 1, "<script": 1}),
        )

    def test_nested_fence_backticks_stay_inside_outer_fence(self) -> None:
        src = (
            "````md\n"
            "```js\n"
            "const x = undefined;\n"
            "```\n"
            "````\n"
        )
        self.assertEqual(_extract_source_code_leak_tokens(src), Counter({"undefined": 1}))

    def test_case_normalized_counts(self) -> None:
        src = "```js\nconst a = [Object Object];\nconst b = [object object];\n```\n"
        self.assertEqual(
            _extract_source_code_leak_tokens(src),
            Counter({"[object object]": 2}),
        )

    def test_check_text_leaks_skips_only_up_to_allowed_count(self) -> None:
        self.assertEqual(
            _check_text_leaks("if (x !== undefined)", allowed_html_tokens=Counter({"undefined": 1})),
            [],
        )
        findings = _check_text_leaks(
            "undefined and UNDEFINED",
            allowed_html_tokens=Counter({"undefined": 1}),
        )
        self.assertEqual([f.rule_id for f in findings], ["HF-PDF-LEAK-HTML"])


@skip_unless_module("pypdf")
class TestAuditPdfHtmlLeakAllowlist(unittest.TestCase):
    def _html_leaks(self, report) -> list:
        return [f for f in report.findings if f.rule_id == "HF-PDF-LEAK-HTML"]

    def test_fenced_ts_undefined_with_source_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "sample.pdf"
            src = tmp / "sample.md"
            _write_text_pdf(pdf, ["Algorithms", "if (oldest !== undefined) return;"])
            src.write_text(
                "# Algorithms\n\n```ts\nif (oldest !== undefined) return;\n```\n",
                encoding="utf-8",
            )
            report = audit_pdf(pdf, source_path=src)
            self.assertEqual(self._html_leaks(report), [])
            self.assertTrue(report.ok, report.findings)

    def test_inline_code_token_with_source_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "inline.pdf"
            src = tmp / "inline.md"
            _write_text_pdf(pdf, ["Notes", "Value may be NaN when empty."])
            src.write_text("# Notes\n\nValue may be `NaN` when empty.\n", encoding="utf-8")
            report = audit_pdf(pdf, source_path=src)
            self.assertEqual(self._html_leaks(report), [])
            self.assertTrue(report.ok, report.findings)

    def test_undefined_with_source_not_containing_token_in_code_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "prose.pdf"
            src = tmp / "prose.md"
            _write_text_pdf(pdf, ["Algorithms", "undefined"])
            src.write_text("# Algorithms\n\nProse says undefined without code.\n", encoding="utf-8")
            report = audit_pdf(pdf, source_path=src)
            self.assertEqual(len(self._html_leaks(report)), 1)
            self.assertFalse(report.ok)

    def test_undefined_without_source_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf = Path(tmpdir) / "nosrc.pdf"
            _write_text_pdf(pdf, ["if (oldest !== undefined)"])
            report = audit_pdf(pdf)
            self.assertEqual(len(self._html_leaks(report)), 1)
            self.assertFalse(report.ok)

    def test_undefined_twice_when_source_code_has_once_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "extra.pdf"
            src = tmp / "extra.md"
            _write_text_pdf(pdf, ["Algorithms", "undefined", "undefined"])
            src.write_text("# Algorithms\n\n```ts\nconst x = undefined;\n```\n", encoding="utf-8")
            report = audit_pdf(pdf, source_path=src)
            self.assertEqual(len(self._html_leaks(report)), 1)
            self.assertFalse(report.ok)

    def test_missing_source_path_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "missing_src.pdf"
            _write_text_pdf(pdf, ["undefined"])
            report = audit_pdf(pdf, source_path=tmp / "does_not_exist.md")
            self.assertEqual(len(self._html_leaks(report)), 1)
            self.assertFalse(report.ok)

    def test_booklet_mode_with_source_respects_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf = tmp / "booklet.pdf"
            src = tmp / "booklet.md"
            _write_text_pdf(pdf, ["Chapter 1", "if (oldest !== undefined) return;"])
            src.write_text(
                "# Chapter 1\n\n```ts\nif (oldest !== undefined) return;\n```\n",
                encoding="utf-8",
            )
            report = audit_pdf(pdf, source_path=src, booklet=True)
            self.assertEqual(self._html_leaks(report), [])
            self.assertTrue(report.ok, report.findings)


@skip_unless_module("pypdf")
class TestAuditPdfPiiSeverity(unittest.TestCase):
    def test_uuid_and_drive_are_warning_non_blocking(self) -> None:
        uuid_parts = ("12345678", "1234", "4234", "8234", "123456789012")
        fake_uuid = "-".join(uuid_parts)
        fake_drive = "https://" + "docs.google.com" + "/document/d/" + ("1" + "AbCdEf" * 5)
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf = Path(tmpdir) / "advisory.pdf"
            _write_text_pdf(pdf, ["Notes", f"ID {fake_uuid}", fake_drive])
            report = audit_pdf(pdf)
            self.assertTrue(report.ok, report.findings)
            pii = [f for f in report.findings if f.rule_id == "HF-PDF-PII"]
            by_ctx = {f.context: f.severity for f in pii}
            self.assertEqual(by_ctx.get("HF-PII-UUID"), Severity.WARNING)
            self.assertEqual(by_ctx.get("HF-PII-DRIVE"), Severity.WARNING)

    def test_core_pii_rules_remain_error_blocking(self) -> None:
        from hyperfocused.models import ProjectManifest

        fake_path = "/" + "Users" + "/" + "someone" + "/secret.txt"
        fake_uri = "file" + "://" + fake_path
        fake_email = "person" + "@" + "corp-internal" + ".test"
        fake_token = "sk-" + ("a" * 24)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            pdf = root / "core_pii.pdf"
            _write_text_pdf(pdf, [fake_path, fake_uri, fake_email, fake_token, "CUSTOM_42"])
            manifest = ProjectManifest(
                schema_version=1,
                root_dir=root,
                slug="pii-test",
                title="PII Test",
                subtitle="",
                author="",
                lang="en",
                baseline_date="2025-01-01",
                output_dir="output",
                assets_dir="assets",
                profiles_dir="profiles",
                documents=[],
                curiosities=[],
                lint={"extra_pii_patterns": [r"CUSTOM_\d+"]},
                render={},
                mermaid_map={},
                callouts=[],
                urls={},
                publish={},
                raw={},
            )
            report = audit_pdf(pdf, manifest=manifest)
            self.assertFalse(report.ok)
            pii = [f for f in report.findings if f.rule_id == "HF-PDF-PII"]
            by_ctx = {f.context: f.severity for f in pii}
            for rule in (
                "HF-PII-PATH",
                "HF-PII-URI",
                "HF-PII-EMAIL",
                "HF-PII-TOKEN",
                "HF-PII-EXTRA",
            ):
                self.assertEqual(by_ctx.get(rule), Severity.ERROR, pii)


if __name__ == "__main__":
    unittest.main()
