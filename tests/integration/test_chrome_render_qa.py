"""Live Chrome PDF rendering, booklet TOC/cover QA, font embedding, and CSP/XSS checks."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import tests._support
from hyperfocused.doctor import _find_chrome
from hyperfocused.models import ExitCode
from hyperfocused.parse.ir import Booklet
from hyperfocused.parse.markdown import build_document
from hyperfocused.presets.schema import load_alerts, load_preset
from hyperfocused.qa.pdf_audit import audit_pdf
from hyperfocused.render.backend import RenderOptions
from hyperfocused.render.chrome import ChromeBackend

REPO_ROOT = Path(__file__).resolve().parents[2]

# Minimal valid 1x1 PNG (RGBA)
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _chrome_available() -> bool:
    return _find_chrome(os.environ, shutil.which, os.path.isfile) is not None


def _pdffonts_type3_and_embedded(pdf_path: Path) -> tuple[list[str], list[str], list[str]]:
    """Return (type3_names, cid_embedded_atkinson_names, unembedded_atkinson_names)."""
    proc = subprocess.run(
        ["pdffonts", str(pdf_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    type3: list[str] = []
    cid_embedded_atkinson: list[str] = []
    unembedded_atkinson: list[str] = []
    for line in proc.stdout.splitlines()[2:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        name = parts[0]
        if "Type 3" in line:
            type3.append(name)
        if "Atkinson" in name:
            # pdffonts columns: name, type (may contain spaces), encoding, emb, sub, uni, obj, gen
            is_cid = "CID" in line
            is_embedded = re.search(r"\bIdentity-[HV]\s+yes\b", line) is not None or (
                len(parts) >= 6 and parts[-5] == "yes"
            )
            if is_cid and is_embedded:
                cid_embedded_atkinson.append(name)
            else:
                unembedded_atkinson.append(name)
    return type3, cid_embedded_atkinson, unembedded_atkinson


def _run_py_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    return subprocess.run(
        [sys.executable, "-B", "-m", "hyperfocused", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@unittest.skipUnless(_chrome_available(), "Google Chrome / Chromium is not installed")
@tests._support.skip_unless_module("markdown_it")
@tests._support.skip_unless_module("pypdf")
class TestChromeRenderQa(unittest.TestCase):
    def _render_preset(self, slug: str, md_text: str, out_dir: Path) -> Path:
        preset = load_preset(slug)
        md_path = out_dir / f"{slug}.md"
        md_path.write_text(md_text, encoding="utf-8")
        doc = build_document(md_text, source_path=md_path, preset=preset)
        pdf_path = out_dir / f"{slug}.pdf"
        backend = ChromeBackend(alerts=load_alerts(preset))
        result = backend.render(
            doc,
            preset,
            pdf_path,
            RenderOptions(
                medium="screen",
                density="standard",
                page_size="A4",
                pdf_standard="",
                generate_outlines=True,
                project_root=out_dir,
            ),
        )
        self.assertTrue(result.out_path.is_file())
        self.assertGreater(result.out_path.stat().st_size, 1000)
        return result.out_path

    def test_chrome_presets_render_and_audit_clean(self) -> None:
        samples = {
            "technical-guide": (
                "# Signal Pipeline Guide\n\n"
                "## Overview\n\n"
                "This reference covers the sampling equation $y = mx + b$.\n\n"
                "| Stage | Budget | Status |\n| --- | --- | --- |\n"
                "| Capture | 4 ms | Active |\n| Filter | 2 ms | Active |\n"
            ),
            "workbench-howto": (
                "# Bench Power Supply Check\n\n"
                "> [!DANGER]\n> Disconnect mains power before opening the chassis.\n\n"
                "> [!WARNING]\n> Discharge filter capacitors before probing.\n\n"
                "> [!CAUTION]\n> Use insulated probe tips rated for the load.\n\n"
                "> [!NOTICE]\n> Record baseline voltage in the lab log.\n\n"
                "## Procedure\n\nVerify rail stability at 5.0 V DC.\n"
            ),
            "dyslexia-zine": (
                "# Why Bridges Stay Standing\n\n"
                "Bridges move loads from the deck down to the ground.\n\n"
                "## Simple Forces\n\n"
                "- **Push forces:** Squeeze stone blocks together tightly.\n"
                "- **Pull forces:** Stretch steel cables across the span.\n"
            ),
            "kids": (
                "# How Paper Airplanes Fly\n\n"
                "Air pushes up on wings when you toss a plane gently.\n\n"
                "## Try It Yourself!\n\n"
                "Fold a sheet of notebook paper and measure how far it glides.\n"
            ),
            "teens": (
                "# Testing Reaction Time\n\n"
                "Gravity accelerates a falling ruler smoothly toward the floor.\n\n"
                "## How Do We Know?\n\n"
                "Repeat five trials and compare the middle measurement.\n"
            ),
            "executive-brief": (
                "# Quarterly Reliability Brief\n\n"
                "Service latency fell by 24 percent across the core fleet.\n\n"
                "| Metric | Target | Actual |\n| --- | --- | --- |\n"
                "| Availability | 99.9% | 99.95% |\n| p95 Latency | 120 ms | 91 ms |\n"
            ),
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            for slug, md_text in samples.items():
                with self.subTest(preset=slug):
                    pdf_path = self._render_preset(slug, md_text, out_dir)
                    report = audit_pdf(pdf_path, preset=load_preset(slug))
                    self.assertTrue(
                        report.ok,
                        f"audit-pdf failed for {slug}: {[f.to_dict() for f in report.findings]}",
                    )
                    self.assertEqual(report.metrics["type3_fonts"], [], slug)
                    self.assertEqual(report.metrics["unembedded_fonts"], [], slug)
                    self.assertGreater(report.metrics["outline_count"], 0, slug)
                    if shutil.which("pdffonts"):
                        type3, cid_emb, unemb = _pdffonts_type3_and_embedded(pdf_path)
                        self.assertEqual(type3, [], f"pdffonts Type 3 in {slug}: {type3}")
                        self.assertEqual(unemb, [], f"Non-CID/unembedded Atkinson in {slug}: {unemb}")
                        self.assertTrue(cid_emb, f"CID embedded Atkinson fonts missing in {slug}")

    def test_chrome_booklet_toc_cover_math_and_iframe_block(self) -> None:
        import pypdf

        file_scheme = "file" + ":///"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fig_path = root / "tiny.png"
            fig_path.write_bytes(_TINY_PNG)

            preset = load_preset("technical-guide")
            ch1_text = (
                "# 01 — Foundations of Acoustics\n\n"
                "Sound pressure oscillates around ambient air pressure. "
                "Inline wave speed is $c = \\sqrt{\\frac{\\gamma R T}{M}}$.\n\n"
                "$$\nL_p = 20 \\log_{10}\\left(\\frac{p}{p_0}\\right)\n$$\n\n"
                "![Reference pixel](tiny.png)\n\n"
                "| Band | Freq | Role |\n| --- | --- | --- |\n"
                "| Low | 60 Hz | Warmth |\n| Mid | 1 kHz | Voice |\n\n"
                f'<iframe src="{file_scheme}etc/hosts"></iframe>\n'
            )
            ch2_text = (
                "# 02 — Room Modes\n\n"
                "Parallel walls form standing waves at predictable frequencies.\n\n"
                "> [!NOTE]\n> Corner traps damp low-frequency pressure maxima.\n"
            )
            ch1_path = root / "ch1.md"
            ch2_path = root / "ch2.md"
            ch1_path.write_text(ch1_text, encoding="utf-8")
            ch2_path.write_text(ch2_text, encoding="utf-8")

            doc1 = build_document(ch1_text, source_path=ch1_path, preset=preset)
            doc2 = build_document(ch2_text, source_path=ch2_path, preset=preset)
            booklet = Booklet(
                title="Acoustics Field Booklet",
                subtitle="Chrome Booklet QA Fixture",
                meta={"author": "QA Suite"},
                intro_note="Two concise chapters verifying cover, TOC, math, figure, and CSP.",
                chapters=(doc1, doc2),
            )

            pdf_path = root / "acoustics-booklet.pdf"
            backend = ChromeBackend(alerts=load_alerts(preset))
            result = backend.render(
                booklet,
                preset,
                pdf_path,
                RenderOptions(
                    medium="screen",
                    density="standard",
                    page_size="A4",
                    pdf_standard="",
                    generate_outlines=True,
                    project_root=root,
                ),
            )
            self.assertTrue(result.out_path.is_file())

            report = audit_pdf(pdf_path, preset=preset, booklet=True)
            self.assertTrue(
                report.ok,
                f"booklet audit-pdf failed: {[f.to_dict() for f in report.findings]}",
            )
            self.assertEqual(report.metrics["type3_fonts"], [])
            self.assertEqual(report.metrics["unembedded_fonts"], [])
            self.assertGreater(report.metrics["outline_count"], 0)

            cli_audit = _run_py_cli("audit-pdf", "--booklet", "--json", str(pdf_path))
            self.assertEqual(
                cli_audit.returncode, int(ExitCode.OK), cli_audit.stdout + cli_audit.stderr
            )
            cli_payload = json.loads(cli_audit.stdout)
            self.assertTrue(cli_payload["ok"], cli_payload)

            reader = pypdf.PdfReader(str(pdf_path), strict=True)
            self.assertGreaterEqual(len(reader.pages), 4)
            page_texts = [(p.extract_text() or "") for p in reader.pages]
            full_text = "\n".join(page_texts)

            # Security: iframe/file target must not be loaded or executed; html=False escapes it to literal text
            self.assertNotIn("127.0.0.1", full_text.lower())
            self.assertNotIn("localhost", full_text.lower())
            for page in reader.pages:
                annots = page.get("/Annots") or []
                for ref in annots:
                    annot = ref.get_object()
                    action = annot.get("/A")
                    if action is not None:
                        uri = str(action.get_object().get("/URI", ""))
                        self.assertNotIn("etc/hosts", uri.lower())

            # Cover must not produce a blank trailing page
            page2_non_ws = len(re.sub(r"\s+", "", page_texts[1]))
            self.assertGreater(page2_non_ws, 30, f"Page 2 appears blank: {page_texts[1]!r}")

            # TOC must strip duplicate "01 — " prefix
            toc_text = page_texts[1]
            self.assertIn("Foundations of Acoustics", toc_text)
            self.assertNotRegex(toc_text, r"01\s*[—–\-:]\s*01\s*[—–\-:]")
            self.assertNotRegex(toc_text, r"02\s*[—–\-:]\s*02\s*[—–\-:]")

            if shutil.which("pdffonts"):
                type3, cid_emb, unemb = _pdffonts_type3_and_embedded(pdf_path)
                self.assertEqual(type3, [])
                self.assertEqual(unemb, [])
                self.assertTrue(cid_emb)

    def test_chrome_arrows_task_checklist_and_backtick_parity(self) -> None:
        md_text = (
            "# Signal Chain Reference\n\n"
            "Path: Mic → Preamp ↔ Interface ← Return ↑ Gain ↓ Level (4K HDR→1080p SDR).\n\n"
            "Shortcuts: ⌘Tab ⌥ ⇧ ⌃ ⏎ ␣ ↻ ↩\n\n"
            "## Step 2: Pull 5-Tier Encyclopedia MIDI via All Files (`F`)\n\n"
            "Ready to capture.\n\n"
            "## 3. Validated Bass IR Rack (`44.1 kHz`)\n\n"
            "Loaded cabinet impulse.\n\n"
            "## 4. Darkglass `8DgXu_BS` Recipes\n\n"
            "Baseline preset verified.\n\n"
            "## Purged Retired Entities (`974 -> 968`)\n\n"
            "Count updated.\n\n"
            "## Pre-Flight Checklist\n\n"
            "- [ ] Confirm routing A → B and return C ↔ D.\n"
            "- [x] Verify long checklist item wraps cleanly onto a second line with inline alignment.\n"
            "- [ ] Check `44.1 kHz` sample rate lock.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            preset = load_preset("executive-brief")
            pdf_path = self._render_preset("executive-brief", md_text, out_dir)
            md_path = out_dir / "executive-brief.md"

            report = audit_pdf(pdf_path, source_path=md_path, preset=preset)
            self.assertTrue(
                report.ok,
                f"audit-pdf failed: {[f.to_dict() for f in report.findings]}",
            )
            self.assertEqual(report.metrics["type3_fonts"], [])
            self.assertEqual(report.metrics["unembedded_fonts"], [])
            parity_warns = [f for f in report.findings if f.rule_id == "HF-PDF-PARITY"]
            self.assertEqual(parity_warns, [], f"False HF-PDF-PARITY: {parity_warns}")

            # Verify a genuinely missing heading still triggers HF-PDF-PARITY.
            missing_md = out_dir / "missing_heading.md"
            missing_md.write_text(md_text + "\n## Genuinely Missing Heading\n", encoding="utf-8")
            missing_rep = audit_pdf(pdf_path, source_path=missing_md, preset=preset)
            missing_parity = [f for f in missing_rep.findings if f.rule_id == "HF-PDF-PARITY"]
            self.assertEqual(len(missing_parity), 1)

            if shutil.which("pdffonts"):
                type3, cid_emb, unemb = _pdffonts_type3_and_embedded(pdf_path)
                self.assertEqual(type3, [], f"pdffonts Type 3: {type3}")
                self.assertEqual(unemb, [])
                self.assertTrue(cid_emb)


if __name__ == "__main__":
    unittest.main()
