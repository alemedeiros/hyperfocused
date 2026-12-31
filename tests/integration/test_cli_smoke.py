"""Live CLI smoke tests for init, doctor, audit-theme, lint, illustrate, publish."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import tests._support
from hyperfocused.doctor import _find_chrome
from hyperfocused.illustrate.cli_cmd import read_png_dimensions
from hyperfocused.models import ExitCode

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_CLI = REPO_ROOT / "bin" / "hyperfocused"

_CLEAN_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="200" height="100">'
    '<rect x="10" y="10" width="180" height="80" rx="8" fill="#0F766E"/>'
    '<text x="100" y="56" text-anchor="middle" fill="#FFFFFF" font-size="16">OK</text>'
    "</svg>"
)

_XI_INCLUDE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xi="http://www.w3.org/2001/XInclude" '
    'viewBox="0 0 100 100">'
    '<xi:include href="/etc/hosts" parse="text"/>'
    "</svg>"
)


def _run_bin(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [str(BIN_CLI), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_py_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    return subprocess.run(
        [sys.executable, "-B", "-m", "hyperfocused", *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _has_chrome() -> bool:
    return _find_chrome(os.environ, shutil.which, os.path.isfile) is not None


class TestCliSmoke(unittest.TestCase):
    def test_init_and_help(self) -> None:
        help_proc = _run_bin("--help")
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        for cmd in (
            "init",
            "doctor",
            "lint",
            "audit-theme",
            "render",
            "audit-pdf",
            "probe-urls",
            "illustrate",
            "publish",
        ):
            self.assertIn(cmd, help_proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "demo-guide"
            proc = _run_bin(
                "init",
                str(proj),
                "--slug",
                "demo-guide",
                "--title",
                "Demo Guide",
                "--curiosities",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue((proj / "hyperfocused.toml").is_file())
            self.assertTrue((proj / "docs" / "guide.md").is_file())
            self.assertTrue((proj / "curiosities" / "brief" / "chapter-01.md").is_file())

    def test_doctor_json_and_strict_external(self) -> None:
        if not (tests._support.has_module("markdown_it") and tests._support.has_module("pypdf")):
            self.skipTest("markdown_it and pypdf required in active Python for doctor ok=true")
        if not (_has_chrome() and shutil.which("typst") and shutil.which("rsvg-convert")):
            self.skipTest("Chrome, typst, and rsvg-convert required for full doctor pass")

        proc = _run_py_cli("doctor", "--json")
        self.assertEqual(proc.returncode, int(ExitCode.OK), proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["core_failures"], [])
        self.assertTrue(report["checks"]["fonts"]["ok"])
        self.assertEqual(report["checks"]["fonts"]["count"], 8)
        self.assertTrue(report["checks"]["chrome"]["ok"])
        self.assertTrue(report["checks"]["typst"]["ok"])
        self.assertTrue(report["checks"]["rsvg-convert"]["ok"])

        if report["optional_failures"]:
            strict_proc = _run_py_cli("doctor", "--strict-external", "--json")
            self.assertEqual(
                strict_proc.returncode,
                int(ExitCode.EXTERNAL_FAIL),
                strict_proc.stdout + strict_proc.stderr,
            )

    def test_audit_theme_strict_json(self) -> None:
        proc = _run_bin("audit-theme", "--strict", "--json")
        self.assertEqual(proc.returncode, int(ExitCode.OK), proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["metrics"]["presets_checked"], 8)
        self.assertGreater(report["metrics"]["alerts_checked"], 0)
        self.assertEqual(report["findings"], [])

    @tests._support.skip_unless_module("markdown_it")
    def test_lint_hard_and_soft_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / "hyperfocused.toml"
            manifest_path.write_text(
                'schema_version = 1\n\n'
                '[project]\nslug = "lint-demo"\ntitle = "Lint Demo"\n\n'
                '[lint]\nbanned_urls = ["banned.example.invalid"]\n',
                encoding="utf-8",
            )

            # 1. Bad GFM table (HF-L001)
            bad_table = root / "bad_table.md"
            bad_table.write_text("# Table\n\n| A | B |\n| --- | --- |\n| 1 |\n", encoding="utf-8")
            p = _run_py_cli("lint", "--json", "--manifest", str(manifest_path), str(bad_table))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L001", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 2. Odd $ (HF-L002)
            bad_dollar = root / "bad_dollar.md"
            bad_dollar.write_text("# Math\n\nPrice is $5 only.\n", encoding="utf-8")
            p = _run_py_cli("lint", "--json", "--manifest", str(manifest_path), str(bad_dollar))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L002", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 3. Raw Mermaid (HF-L003) and --allow-raw-mermaid downgrades Mermaid only
            mermaid_doc = root / "mermaid.md"
            mermaid_doc.write_text(
                "# Flow\n\n```mermaid\ngraph LR\n  A-->B\n```\n", encoding="utf-8"
            )
            p_hard = _run_py_cli("lint", "--json", str(mermaid_doc))
            self.assertEqual(p_hard.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L003", {f["rule_id"] for f in json.loads(p_hard.stdout)["findings"]})

            p_allow = _run_py_cli("lint", "--json", "--allow-raw-mermaid", str(mermaid_doc))
            self.assertEqual(p_allow.returncode, int(ExitCode.OK), p_allow.stdout)
            findings = json.loads(p_allow.stdout)["findings"]
            self.assertTrue(any(f["rule_id"] == "HF-L003" and f["severity"] == "warning" for f in findings))

            p_allow_strict = _run_py_cli(
                "lint", "--json", "--allow-raw-mermaid", "--strict", str(mermaid_doc)
            )
            self.assertEqual(p_allow_strict.returncode, int(ExitCode.FAIL))

            mermaid_and_table = root / "mermaid_table.md"
            mermaid_and_table.write_text(
                "# Combo\n\n```mermaid\ngraph LR\n  A-->B\n```\n\n| A | B |\n| --- | --- |\n| 1 |\n",
                encoding="utf-8",
            )
            p_combo = _run_py_cli("lint", "--json", "--allow-raw-mermaid", str(mermaid_and_table))
            self.assertEqual(p_combo.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L001", {f["rule_id"] for f in json.loads(p_combo.stdout)["findings"]})

            # 4. Banned URL (HF-L004)
            banned_doc = root / "banned.md"
            banned_doc.write_text(
                "# Links\n\nSee [site](https://banned.example.invalid/doc).\n",
                encoding="utf-8",
            )
            p = _run_py_cli("lint", "--json", "--manifest", str(manifest_path), str(banned_doc))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L004", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 5. Broken #L anchor (HF-L005)
            anchor_doc = root / "anchor.md"
            anchor_doc.write_text("# Anchor\n\nSee [lines](#L99-L120).\n", encoding="utf-8")
            p = _run_py_cli("lint", "--json", str(anchor_doc))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L005", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 6. file:// link (HF-L005)
            file_scheme = "file" + ":///"
            file_doc = root / "file_link.md"
            file_doc.write_text(f"# File\n\n[local]({file_scheme}etc/hosts)\n", encoding="utf-8")
            p = _run_py_cli("lint", "--json", str(file_doc))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L005", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 7. Dynamic PII (HF-L006) — constructed at runtime so repo stays PII-free
            fake_path = "/" + "Users" + "/" + "synthetic_person" + "/secret.txt"
            pii_doc = root / "pii.md"
            pii_doc.write_text(f"# PII\n\nLeak: {fake_path}\n", encoding="utf-8")
            p = _run_py_cli("lint", "--json", str(pii_doc))
            self.assertEqual(p.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L006", {f["rule_id"] for f in json.loads(p.stdout)["findings"]})

            # 8. Skipped heading on accessible-ear-first AND typst ua-1 (HF-L008)
            skip_doc = root / "skip.md"
            skip_doc.write_text("# Top\n\n### Skipped\n\nPlain text.\n", encoding="utf-8")
            p_ef = _run_py_cli("lint", "--json", "--preset", "accessible-ear-first", str(skip_doc))
            self.assertEqual(p_ef.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L008", {f["rule_id"] for f in json.loads(p_ef.stdout)["findings"]})

            p_ua1 = _run_py_cli(
                "lint", "--json", "--engine", "typst", "--pdf-standard", "ua-1", str(skip_doc)
            )
            self.assertEqual(p_ua1.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L008", {f["rule_id"] for f in json.loads(p_ua1.stdout)["findings"]})

            # 9. Italics on accessible-ear-first (HF-L009)
            ital_doc = root / "italics.md"
            ital_doc.write_text(
                "# Top\n\nDo not use *italics* here.\n\n"
                "## Audio-Tactile Visual Description\n\nOverview. Values. Presentation.\n",
                encoding="utf-8",
            )
            p_it = _run_py_cli("lint", "--json", "--preset", "accessible-ear-first", str(ital_doc))
            self.assertEqual(p_it.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L009", {f["rule_id"] for f in json.loads(p_it.stdout)["findings"]})

            # 10. Missing ATVD sub-markers (HF-L010)
            atvd_doc = root / "atvd.md"
            atvd_doc.write_text(
                "# Top\n\n## Audio-Tactile Visual Description\n\nOverview only.\n",
                encoding="utf-8",
            )
            p_atvd = _run_py_cli(
                "lint", "--json", "--preset", "accessible-ear-first", str(atvd_doc)
            )
            self.assertEqual(p_atvd.returncode, int(ExitCode.FAIL))
            self.assertIn("HF-L010", {f["rule_id"] for f in json.loads(p_atvd.stdout)["findings"]})

            # 11. Parsed math in dyslexia-zine and kids (HF-L011)
            math_doc = root / "math.md"
            math_doc.write_text("# Math\n\nEnergy is $E = mc^2$.\n", encoding="utf-8")
            for slug in ("dyslexia-zine", "kids"):
                pm = _run_py_cli("lint", "--json", "--preset", slug, str(math_doc))
                self.assertEqual(pm.returncode, int(ExitCode.FAIL), slug)
                self.assertIn("HF-L011", {f["rule_id"] for f in json.loads(pm.stdout)["findings"]})

            # 12. Soft-warn exit=0, hard under --strict (exit=1)
            soft_doc = root / "soft.md"
            soft_doc.write_text(
                "# Accessible Check\n\n"
                "Look at the red box on the left side.\n\n"
                "## Audio-Tactile Visual Description\n\n"
                "Overview: one box. Values: none. Presentation: text.\n",
                encoding="utf-8",
            )
            p_soft = _run_py_cli(
                "lint", "--json", "--preset", "accessible-ear-first", str(soft_doc)
            )
            self.assertEqual(p_soft.returncode, int(ExitCode.OK), p_soft.stdout)
            self.assertIn("HF-L024", {f["rule_id"] for f in json.loads(p_soft.stdout)["findings"]})

            p_strict = _run_py_cli(
                "lint", "--json", "--preset", "accessible-ear-first", "--strict", str(soft_doc)
            )
            self.assertEqual(p_strict.returncode, int(ExitCode.FAIL))

    @tests._support.skip_unless_binary("rsvg-convert")
    def test_illustrate_svg2png_and_verify_dual_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_svg = root / "bad.svg"
            bad_svg.write_text(_XI_INCLUDE_SVG, encoding="utf-8")
            bad_out = root / "bad.png"
            p_bad = _run_bin("illustrate", "svg2png", str(bad_svg), "-o", str(bad_out), "--json")
            self.assertEqual(p_bad.returncode, int(ExitCode.FAIL), p_bad.stdout + p_bad.stderr)
            self.assertIn("HF-SVG-UNSAFE", {f["rule_id"] for f in json.loads(p_bad.stdout)["findings"]})
            self.assertFalse(bad_out.exists())

            good_svg = root / "good.svg"
            good_svg.write_text(_CLEAN_SVG, encoding="utf-8")
            concept_png = root / "wave_concept.png"
            computed_png = root / "wave_computed.png"
            for out_png, width in ((concept_png, 320), (computed_png, 400)):
                p_ok = _run_bin(
                    "illustrate",
                    "svg2png",
                    str(good_svg),
                    "-o",
                    str(out_png),
                    "-w",
                    str(width),
                    "--json",
                )
                self.assertEqual(p_ok.returncode, int(ExitCode.OK), p_ok.stdout + p_ok.stderr)
                w, h = read_png_dimensions(out_png.read_bytes())
                self.assertEqual(w, width)
                self.assertGreater(h, 0)

            p_pair = _run_bin(
                "illustrate",
                "verify",
                "--dual-pair",
                str(concept_png),
                str(computed_png),
                "--json",
            )
            self.assertEqual(p_pair.returncode, int(ExitCode.OK), p_pair.stdout + p_pair.stderr)

            p_half = _run_bin(
                "illustrate",
                "verify",
                "--dual-pair",
                str(concept_png),
                "--json",
            )
            self.assertEqual(p_half.returncode, int(ExitCode.FAIL))

    def test_publish_local_drive_and_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            docs = root / "docs"
            docs.mkdir(parents=True)
            nested = root / "notes" / "sub"
            nested.mkdir(parents=True)
            meta = root / "metadata"
            meta.mkdir()

            guide = docs / "guide.md"
            guide.write_text("# Guide\n\nSee [extra](../notes/sub/extra.md).\n", encoding="utf-8")
            extra = nested / "extra.md"
            extra.write_text("# Extra\n\nClean content.\n", encoding="utf-8")
            (meta / "index.txt").write_text("keep", encoding="utf-8")
            gdoc = nested / "report.gdoc"
            gdoc.write_text('{"doc_id":"1AbCdEfGhIjKlMnOpQrStUvWxYz012345"}', encoding="utf-8")
            gsheet = root / "tracker.gsheet"
            gsheet.write_text('{"doc_id":"1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654"}', encoding="utf-8")
            (root / "output.pdf").write_bytes(b"%PDF-1.7\n")
            (root / "hyperfocused.toml").write_text(
                'schema_version = 1\n\n[project]\nslug = "pub-demo"\ntitle = "Pub Demo"\n',
                encoding="utf-8",
            )

            orig_guide_ino = guide.stat().st_ino
            orig_extra_ino = extra.stat().st_ino

            # --target drive protects nested .gdoc/.gsheet/metadata/ and preserves inodes
            p_drive = _run_bin("publish", "--target", "drive", "--dest", str(root), "--json")
            self.assertEqual(p_drive.returncode, int(ExitCode.OK), p_drive.stdout + p_drive.stderr)
            self.assertTrue((root / "_markdown_source" / "docs" / "guide.md").is_file())
            self.assertEqual(
                (root / "_markdown_source" / "docs" / "guide.md").stat().st_ino,
                orig_guide_ino,
            )
            self.assertEqual(
                (root / "_markdown_source" / "notes" / "sub" / "extra.md").stat().st_ino,
                orig_extra_ino,
            )
            self.assertTrue(gdoc.is_file())
            self.assertTrue(gsheet.is_file())
            self.assertTrue((meta / "index.txt").is_file())
            self.assertTrue((root / "output.pdf").is_file())

            # 2nd run idempotent exit=0
            p_idem = _run_bin("publish", "--target", "local", "--dest", str(root), "--json")
            self.assertEqual(p_idem.returncode, int(ExitCode.OK), p_idem.stdout + p_idem.stderr)
            self.assertEqual(json.loads(p_idem.stdout)["metrics"]["status"], "SKIP")

            # --target git strips stubs and _markdown_source and preserves SHA-256
            git_src = Path(tmp) / "git_src"
            (git_src / "docs").mkdir(parents=True)
            git_doc = git_src / "docs" / "guide.md"
            git_doc.write_text("# Clean Guide\n\nPortable export.\n", encoding="utf-8")
            (git_src / "stub.gdoc").write_text('{"doc_id":"1AbCdEfGhIjKlMnOpQrStUvWxYz012345"}', encoding="utf-8")
            (git_src / "stub.gsheet").write_text('{"doc_id":"1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654"}', encoding="utf-8")
            (git_src / "hyperfocused.toml").write_text(
                'schema_version = 1\n\n[project]\nslug = "git-demo"\ntitle = "Git Demo"\n',
                encoding="utf-8",
            )
            git_out = Path(tmp) / "git_export"
            p_git = _run_bin(
                "publish",
                "--target",
                "git",
                "--manifest",
                str(git_src / "hyperfocused.toml"),
                "--dest",
                str(git_out),
                "--json",
            )
            self.assertEqual(p_git.returncode, int(ExitCode.OK), p_git.stdout + p_git.stderr)
            self.assertEqual(list(git_out.rglob("*.gdoc")), [])
            self.assertEqual(list(git_out.rglob("*.gsheet")), [])
            exported_guide = git_out / "docs" / "guide.md"
            self.assertTrue(exported_guide.is_file())
            self.assertEqual(
                hashlib.sha256(exported_guide.read_bytes()).hexdigest(),
                hashlib.sha256(git_doc.read_bytes()).hexdigest(),
            )

            # Symlink rejection
            sym_root = Path(tmp) / "sym_proj"
            sym_root.mkdir()
            target_file = sym_root / "real.md"
            target_file.write_text("# Real\n", encoding="utf-8")
            (sym_root / "link.md").symlink_to(target_file)
            p_sym = _run_bin("publish", "--target", "local", "--dest", str(sym_root), "--json")
            self.assertEqual(p_sym.returncode, int(ExitCode.FAIL))
            self.assertIn(
                "HF-PUBLISH-SYMLINK", {f["rule_id"] for f in json.loads(p_sym.stdout)["findings"]}
            )

            # Link escape rejection (100% containment)
            esc_root = Path(tmp) / "esc_proj"
            esc_root.mkdir()
            (esc_root / "doc.md").write_text("# Esc\n\n[out](../../outside.md)\n", encoding="utf-8")
            p_esc = _run_bin("publish", "--target", "local", "--dest", str(esc_root), "--json")
            self.assertEqual(p_esc.returncode, int(ExitCode.FAIL))


if __name__ == "__main__":
    unittest.main()
