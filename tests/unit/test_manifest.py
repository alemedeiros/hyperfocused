"""Unit tests for foundation modules: manifest, plugin.json, presets, svgsafe, pii, init, CLI."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from tests import _support as _test_support  # noqa: F401

# isort: split

from hyperfocused import __version__, cli, init_cmd, svgsafe
from hyperfocused.manifest import ManifestError, find_manifest, load_manifest
from hyperfocused.models import AuditReport, ExitCode, Finding, Severity
from hyperfocused.parse import ir
from hyperfocused.parse.markdown import build_document
from hyperfocused.presets.schema import (
    EngineSpec,
    Preset,
    PresetError,
    TypographySpec,
    load_preset,
    load_preset_from_dicts,
    resolve_typography,
)
from hyperfocused.qa.pii import scan_pii
from hyperfocused.render.backend import (
    RenderOptions,
    RenderResult,
    resolve_engine,
    validate_pdf_standard,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ALLOWLIST = {
    "name",
    "displayName",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "logo",
    "suggestedPrompts",
    "disabled",
}


class PluginMetadataTests(unittest.TestCase):
    def test_plugin_json_allowlist_and_layout(self) -> None:
        data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertTrue(set(data.keys()).issubset(PLUGIN_ALLOWLIST))
        self.assertNotIn("skills", data)
        self.assertEqual(data["logo"], "assets/logo.svg")
        self.assertLessEqual(len(data["suggestedPrompts"]), 3)
        self.assertFalse((REPO_ROOT / "agents").exists())
        self.assertFalse((REPO_ROOT / "rules").exists())
        self.assertEqual(__version__, data["version"])

    def test_models_audit_report_to_dict(self) -> None:
        report = AuditReport(
            tool="demo",
            ok=False,
            findings=[
                Finding(
                    rule_id="HF-001",
                    severity=Severity.ERROR,
                    message="bad",
                    path="doc.md",
                    line=3,
                    col=2,
                )
            ],
            metrics={"count": 1},
        )
        as_dict = report.to_dict()
        self.assertEqual(as_dict["tool"], "demo")
        self.assertFalse(as_dict["ok"])
        self.assertEqual(as_dict["findings"][0]["severity"], "error")
        self.assertEqual(as_dict["metrics"], {"count": 1})


class ManifestTests(unittest.TestCase):
    def _write_manifest(self, root: Path, content: str) -> Path:
        path = root / "hyperfocused.toml"
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_manifest_with_diataxis_and_documents(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path = self._write_manifest(
                root,
                """
schema_version = 1

[project]
slug = "optics-notes"
title = "Optics Notes"
lang = "en"

[paths]
output_dir = "output"
assets_dir = "assets"
profiles_dir = "profiles"

[diataxis]
reference = "docs/reference.md"
howto = { path = "docs/howto.md", preset = "workbench-howto" }

[[documents]]
path = "docs/deep.md"
slot_type = "guide"
preset = "technical-deep-dive"

[[curiosities]]
id = "lay"
title = "Lay Edition"
preset = "curiosity-lay"
source_dir = "curiosities/lay"
chapters = ["ch1.md"]
booklet_filename = "lay-booklet.pdf"

[lint]
extra_pii_patterns = ["SECRET_[0-9]+"]

[mermaid_map]
arch = "assets/arch.svg"
""",
            )
            found = find_manifest(root / "docs" / "nested")
            self.assertEqual(found, manifest_path.resolve())

            manifest = load_manifest(manifest_path)
            self.assertEqual(manifest.slug, "optics-notes")
            self.assertEqual(len(manifest.documents), 3)
            self.assertEqual(manifest.documents[0].slot_type, "reference")
            self.assertEqual(manifest.documents[1].preset, "workbench-howto")
            self.assertEqual(manifest.documents[2].path, "docs/deep.md")
            self.assertEqual(manifest.curiosities[0].booklet_filename, "lay-booklet.pdf")
            self.assertEqual(manifest.mermaid_map["arch"], "assets/arch.svg")

    def test_rejects_traversal_and_bad_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = [
                'schema_version = 2\n[project]\nslug = "ok"\ntitle = "T"\n',
                'schema_version = 1\n[project]\nslug = "../evil"\ntitle = "T"\n',
                'schema_version = 1\n[project]\nslug = "a/b"\ntitle = "T"\n',
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[paths]\nassets_dir = "../outside"\n'
                ),
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[mermaid_map]\nd1 = "../../etc/passwd"\n'
                ),
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[[documents]]\npath = "../escape.md"\n'
                ),
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[[curiosities]]\nid = "c1"\ntitle = "C"\npreset = "p"\n'
                    'source_dir = "curiosities/c1"\nbooklet_filename = "../b.pdf"\n'
                ),
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[[curiosities]]\nid = "c1"\ntitle = "C"\npreset = "p"\n'
                    'source_dir = "curiosities"\nchapters = [".."]\n'
                ),
                (
                    'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                    '[[curiosities]]\nid = "c1"\ntitle = "C"\npreset = "p"\n'
                    'source_dir = "curiosities"\nchapters = ["../../escape.md"]\n'
                ),
            ]
            for content in cases:
                with self.subTest(content=content):
                    p = self._write_manifest(root, content)
                    with self.assertRaises(ManifestError):
                        load_manifest(p)

    def test_rejects_invalid_extra_pii_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = self._write_manifest(
                root,
                """
schema_version = 1
[project]
slug = "ok"
title = "T"
[lint]
extra_pii_patterns = ["[unclosed"]
""",
            )
            with self.assertRaises(ManifestError):
                load_manifest(p)

    def test_rejects_unsafe_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home_str = str(Path.home())
            for bad_out in ("/", home_str, ".git", ".git/sub", "../outside", "."):
                with self.subTest(output_dir=bad_out):
                    escaped = bad_out.replace("\\", "\\\\")
                    p = self._write_manifest(
                        root,
                        f'schema_version = 1\n[project]\nslug = "ok"\ntitle = "T"\n'
                        f'[paths]\noutput_dir = "{escaped}"\n',
                    )
                    with self.assertRaises(ManifestError):
                        load_manifest(p)


class PresetSchemaTests(unittest.TestCase):
    def test_extends_merge_and_keyed_replace(self) -> None:
        sources: dict[str, dict[str, Any]] = {
            "base": {
                "schema_version": 1,
                "slug": "base",
                "display_name": "Base",
                "typography": {"base_pt": 10.5, "lead": 1.45, "fig_max_h_mm": 90.0},
                "palette": {"fg": "#111111", "bg": "#ffffff"},
                "contrast": [
                    {"fg": "#111111", "bg": "#ffffff", "min_wcag": 4.5},
                    {"fg": "#333333", "bg": "#ffffff", "min_wcag": 4.5},
                ],
                "callout": [
                    {"kind": "NOTE", "label": "Note", "fg": "#111111", "bg": "#eeeeee", "border": "#555555"},
                ],
                "editorial": {"heading_no_skip": True},
            },
            "child": {
                "extends": "base",
                "slug": "child",
                "typography": {"base_pt": 11.0, "compact_pt_override": 12.0},
                "contrast": [
                    {"fg": "#111111", "bg": "#ffffff", "min_wcag": 7.0},
                ],
                "callout": [
                    {"kind": "note", "label": "Heads Up", "fg": "#000000", "bg": "#dddddd", "border": "#444444"},
                    {"kind": "TIP", "label": "Tip", "fg": "#002200", "bg": "#eeffee", "border": "#226622"},
                ],
            },
        }
        preset = load_preset_from_dicts("child", sources)
        self.assertEqual(preset.typography.base_pt, 11.0)
        self.assertEqual(preset.typography.lead, 1.45)
        self.assertEqual(len(preset.contrast), 2)
        self.assertEqual(preset.contrast[0].min_wcag, 7.0)
        self.assertEqual(len(preset.callouts), 2)
        self.assertEqual(preset.callouts[0].label, "Heads Up")

    def test_rejects_unknown_editorial_key_and_cycle(self) -> None:
        with self.assertRaises(PresetError):
            load_preset_from_dicts(
                "bad",
                {"bad": {"editorial": {"not_a_real_field": True}}},
            )
        with self.assertRaises(PresetError):
            load_preset_from_dicts(
                "a",
                {"a": {"extends": "b"}, "b": {"extends": "a"}},
            )

    def test_custom_override_requires_extends(self) -> None:
        with self.assertRaises(PresetError):
            load_preset_from_dicts(
                "custom",
                {"base": {"slug": "base"}},
                overrides={"custom": {"slug": "custom"}},
            )

    def test_rejects_traversal_preset_slug(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            profiles_dir = Path(td)
            for bad_slug in ("../other", "a/b", "a\\b", ".", "..", "", "bad\x00slug"):
                with self.subTest(slug=bad_slug), self.assertRaises(PresetError):
                    load_preset(bad_slug, profiles_dir=profiles_dir)

    def test_resolve_typography_order_and_mutual_exclusion(self) -> None:
        preset = load_preset_from_dicts(
            "ear",
            {
                "ear": {
                    "typography": {
                        "base_pt": 11.0,
                        "base_print_pt": 10.0,
                        "large_print_pt": 14.0,
                        "compact_pt_override": 12.0,
                        "lead": 1.5,
                        "fig_max_h_mm": 100.0,
                    }
                }
            },
        )
        screen_std = resolve_typography(preset)
        self.assertEqual(screen_std.base_pt, 11.0)

        print_std = resolve_typography(preset, medium="print")
        self.assertEqual(print_std.base_pt, 10.0)

        large = resolve_typography(preset, medium="print", large_print=True)
        self.assertEqual(large.base_pt, 14.0)

        compact = resolve_typography(preset, density="compact")
        self.assertEqual(compact.base_pt, 12.0)
        self.assertAlmostEqual(compact.lead, 1.42)
        self.assertAlmostEqual(compact.fig_max_h_mm, 84.0)

        airy = resolve_typography(preset, density="airy")
        self.assertEqual(airy.base_pt, 11.5)
        self.assertAlmostEqual(airy.lead, 1.58)
        self.assertAlmostEqual(airy.fig_max_h_mm, 108.0)

        with self.assertRaises(ValueError):
            resolve_typography(preset, density="compact", large_print=True)


class SvgSafeTests(unittest.TestCase):
    def test_allows_safe_svg(self) -> None:
        safe = (
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
            b'<defs><linearGradient id="g"/></defs>'
            b'<rect width="10" height="10" fill="url(#g)"/>'
            b'<use xlink:href="#g"/>'
            b'<image href="data:image/png;base64,iVBORw0KGgo="/>'
            b"</svg>"
        )
        self.assertEqual(svgsafe.sanitize_svg(safe), safe)

    def test_rejects_dangerous_svgs(self) -> None:
        bad_payloads = [
            b'<!DOCTYPE svg SYSTEM "http://evil.example/x.dtd"><svg/>',
            b'<!ENTITY xxe "boom"><svg/>',
            b'<svg xmlns:xi="http://www.w3.org/2001/XInclude"><xi:include href="a"/></svg>',
            b'<svg><script>alert(1)</script></svg>',
            b'<svg><foreignObject><div/></foreignObject></svg>',
            b'<svg><rect onload="x()"/></svg>',
            b'<svg><image href="https://example.org/ext.png"/></svg>',
            b'<svg xmlns:xlink="http://www.w3.org/1999/xlink"><use xlink:href="file:///etc/hosts"/></svg>',
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload), self.assertRaises(svgsafe.SvgSafetyError):
                svgsafe.sanitize_svg(payload)


class PiiScannerTests(unittest.TestCase):
    def test_detects_dynamic_pii_and_exemptions(self) -> None:
        posix_path = "/" + "Users" + "/" + "alice" + "/secret"
        win_path = "C:\\" + "Users" + "\\" + "bob" + "\\doc"
        file_uri = "file://" + "/" + "Users" + "/" + "alice/a.md"
        real_email = "alice" + "@" + "acme.test"
        example_email = "demo" + "@" + "example.com"
        nil_uuid = "00000000-0000-0000-0000-000000000000"
        uuid_parts = ("123e4567", "e89b", "42d3", "a456", "426614174000")
        real_uuid = "-".join(uuid_parts)
        drive_url = "https://" + "docs.google.com/document/d/abc"
        drive_assign = "sheet_id = '" + "1" + ("A" * 28) + "'"
        gh_token = "ghp_" + ("x" * 36)
        priv_key = "-----BEGIN " + "RSA PRIVATE KEY-----"

        lines = [
            posix_path,
            win_path,
            file_uri,
            real_email,
            example_email,
            nil_uuid,
            real_uuid,
            drive_url,
            drive_assign,
            gh_token,
            priv_key,
            "CUSTOM_42",
        ]
        sample = "\n".join(lines)
        matches = scan_pii(sample, extra_patterns=[re.compile(r"CUSTOM_\d+")])
        rule_ids = {m.rule_id for m in matches}
        self.assertTrue(
            {
                "HF-PII-PATH",
                "HF-PII-URI",
                "HF-PII-EMAIL",
                "HF-PII-UUID",
                "HF-PII-DRIVE",
                "HF-PII-TOKEN",
                "HF-PII-EXTRA",
            }.issubset(rule_ids)
        )
        matched_texts = {m.match_text for m in matches}
        self.assertNotIn(example_email, matched_texts)
        self.assertNotIn(nil_uuid, matched_texts)

        strict_matches = scan_pii(example_email, allow_example_emails=False)
        self.assertEqual([m.rule_id for m in strict_matches], ["HF-PII-EMAIL"])

        no_uuid = scan_pii(sample, include_uuid=False)
        self.assertNotIn("HF-PII-UUID", {m.rule_id for m in no_uuid})
        self.assertIn("HF-PII-DRIVE", {m.rule_id for m in no_uuid})
        self.assertIn("HF-PII-PATH", {m.rule_id for m in no_uuid})

        no_drive = scan_pii(sample, include_drive=False)
        self.assertNotIn("HF-PII-DRIVE", {m.rule_id for m in no_drive})
        self.assertIn("HF-PII-UUID", {m.rule_id for m in no_drive})
        self.assertIn("HF-PII-PATH", {m.rule_id for m in no_drive})

        no_advisory = scan_pii(sample, include_uuid=False, include_drive=False)
        self.assertNotIn("HF-PII-UUID", {m.rule_id for m in no_advisory})
        self.assertNotIn("HF-PII-DRIVE", {m.rule_id for m in no_advisory})
        self.assertTrue(
            {
                "HF-PII-PATH",
                "HF-PII-URI",
                "HF-PII-EMAIL",
                "HF-PII-TOKEN",
            }.issubset({m.rule_id for m in no_advisory})
        )


class InitAndCliTests(unittest.TestCase):
    def test_init_creates_manifest_and_blocks_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "demo-project"
            parser = argparse.ArgumentParser()
            sub = parser.add_subparsers(dest="command")
            init_cmd.add_parser(sub)

            args = parser.parse_args(
                ["init", str(target), "--slug", "demo-proj", "--title", "Demo", "--curiosities"]
            )
            args.json = False
            args.quiet = True
            self.assertEqual(init_cmd.run(args), int(ExitCode.OK))
            raw_cur = (target / "hyperfocused.toml").read_text(encoding="utf-8")
            self.assertTrue(raw_cur.endswith("\n"))
            self.assertFalse(raw_cur.endswith("\n\n"))
            loaded = load_manifest(target / "hyperfocused.toml")
            self.assertEqual(loaded.slug, "demo-proj")
            self.assertEqual(len(loaded.curiosities), 1)

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                self.assertEqual(init_cmd.run(args), int(ExitCode.FAIL))

            args_force = parser.parse_args(
                ["init", str(target), "--slug", "demo-proj", "--force"]
            )
            args_force.json = False
            args_force.quiet = True
            self.assertEqual(init_cmd.run(args_force), int(ExitCode.OK))
            raw_plain = (target / "hyperfocused.toml").read_text(encoding="utf-8")
            self.assertTrue(raw_plain.endswith("\n"))
            self.assertFalse(raw_plain.endswith("\n\n"))

    def test_init_json_flag_and_valid_default_presets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "json-proj"
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli.main(["init", str(target), "--curiosities", "--json"])
            self.assertEqual(rc, int(ExitCode.OK))
            payload = json.loads(out_buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["slug"], "json-proj")

            manifest = load_manifest(target / "hyperfocused.toml")
            self.assertEqual(manifest.render.get("default_engine"), "chrome")
            self.assertNotIn("engine", manifest.render)
            self.assertEqual(manifest.documents[0].preset, "technical-guide")
            self.assertEqual(manifest.curiosities[0].preset, "dyslexia-zine")
            # Confirm both scaffolded presets load cleanly.
            self.assertEqual(load_preset(manifest.documents[0].preset).slug, "technical-guide")
            self.assertEqual(load_preset(manifest.curiosities[0].preset).slug, "dyslexia-zine")

    def test_cli_help(self) -> None:
        out_buf = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, redirect_stdout(out_buf):
            cli.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("hyperfocused", out_buf.getvalue())
        self.assertIn("init", out_buf.getvalue())

    def test_cli_entrypoint_via_subprocess(self) -> None:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "hyperfocused", "--help"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("usage: hyperfocused", proc.stdout)


class BackendAndIrTests(unittest.TestCase):
    def _make_preset(self, default: str = "chrome", enforce: str = "") -> Preset:
        return load_preset_from_dicts(
            "p",
            {
                "p": {
                    "slug": "p",
                    "engine": {"default": default, "enforce": enforce, "pdf_standard": "ua-1"},
                }
            },
        )

    def test_resolve_engine_precedence_and_enforce(self) -> None:
        p = self._make_preset(default="typst")
        self.assertEqual(resolve_engine(p), "typst")
        self.assertEqual(resolve_engine(p, edition_engine="chrome"), "chrome")
        self.assertEqual(resolve_engine(p, edition_engine="chrome", cli_engine="typst"), "typst")

        enforced = self._make_preset(default="typst", enforce="typst")
        self.assertEqual(resolve_engine(enforced, cli_engine="typst"), "typst")
        with self.assertRaises(ValueError):
            resolve_engine(enforced, cli_engine="chrome")
        with self.assertRaises(ValueError):
            resolve_engine(enforced, edition_engine="chrome")
        with self.assertRaises(ValueError):
            resolve_engine(p, cli_engine="wkhtmltopdf")

    def test_validate_pdf_standard(self) -> None:
        self.assertEqual(validate_pdf_standard("ua-1", "typst"), "ua-1")
        self.assertEqual(validate_pdf_standard("", "chrome"), "")
        with self.assertRaises(ValueError) as ctx:
            validate_pdf_standard("ua-2", "typst")
        self.assertIn("0.15", str(ctx.exception))

    def test_ir_math_variants_and_markdown_stub(self) -> None:
        expr = ir.Frac(ir.Num("1"), ir.Sqrt(ir.Ident("x")))
        doc = ir.Document(
            meta={},
            title="Test",
            blocks=(
                ir.Heading(1, (ir.Text("Test"),), "Test", line=1),
                ir.MathBlock(raw=r"\frac{1}{\sqrt{x}}", ast=expr, line=2),
            ),
        )
        booklet = ir.Booklet(title="B", subtitle="", meta={}, intro_note="", chapters=(doc,))
        self.assertEqual(len(booklet.chapters), 1)
        self.assertEqual(EngineSpec().pdf_standard, "ua-1")
        self.assertEqual(TypographySpec().base_pt, 10.5)
        self.assertEqual(RenderOptions().pdf_standard, "ua-1")
        self.assertEqual(RenderResult(Path("a.pdf"), "chrome").engine, "chrome")
        if importlib.util.find_spec("markdown_it") is not None:
            parsed = build_document("# Hello")
            self.assertIsInstance(parsed, ir.Document)
            self.assertEqual(parsed.title, "Hello")
        else:
            with self.assertRaisesRegex(RuntimeError, "markdown-it-py"):
                build_document("# Hello")


if __name__ == "__main__":
    unittest.main()
