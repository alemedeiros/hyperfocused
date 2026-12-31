"""Live Typst PDF/UA-1 rendering, struct tree, math, colorspace, and engine-enforce QA."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import tests._support
from hyperfocused.models import ExitCode
from hyperfocused.parse.markdown import build_document
from hyperfocused.presets.schema import load_preset
from hyperfocused.qa.pdf_audit import audit_pdf
from hyperfocused.render.backend import RenderOptions
from hyperfocused.render.typst import TypstBackend

REPO_ROOT = Path(__file__).resolve().parents[2]

# Minimal valid 1x1 PNG (RGBA)
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _walk_struct_tree(node: Any, seen: set[tuple[int, int]], roles: set[str], alts: list[str]) -> None:
    if node is None:
        return
    idnum = getattr(node, "idnum", None)
    gen = getattr(node, "generation", None)
    if isinstance(idnum, int) and isinstance(gen, int):
        key = (idnum, gen)
        if key in seen:
            return
        seen.add(key)
    try:
        obj = node.get_object()
    except AttributeError:
        obj = node
    if isinstance(obj, list):
        for item in obj:
            _walk_struct_tree(item, seen, roles, alts)
        return
    if not isinstance(obj, dict):
        return
    s = obj.get("/S")
    if s is not None:
        roles.add(str(s))
    alt = obj.get("/Alt")
    if alt is not None:
        alt_str = str(alt).strip()
        if alt_str:
            alts.append(alt_str)
    kids = obj.get("/K")
    if kids is not None:
        _walk_struct_tree(kids, seen, roles, alts)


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


@tests._support.skip_unless_binary("typst")
@tests._support.skip_unless_module("markdown_it")
@tests._support.skip_unless_module("pypdf")
class TestTypstRenderQa(unittest.TestCase):
    def _render_and_verify_ua1(self, slug: str, md_text: str) -> None:
        import pypdf

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diagram.png").write_bytes(_TINY_PNG)
            preset = load_preset(slug)
            md_path = root / f"{slug}.md"
            md_path.write_text(md_text, encoding="utf-8")

            doc = build_document(md_text, source_path=md_path, preset=preset)
            pdf_path = root / f"{slug}.pdf"
            backend = TypstBackend()
            result = backend.render(
                doc,
                preset,
                pdf_path,
                RenderOptions(
                    medium="screen",
                    density="standard",
                    page_size="A4",
                    pdf_standard="ua-1",
                    generate_outlines=True,
                    project_root=root,
                ),
            )
            self.assertTrue(result.out_path.is_file())

            report = audit_pdf(pdf_path, preset=preset, require_ua1=True)
            self.assertTrue(
                report.ok,
                f"Typst UA-1 audit-pdf failed for {slug}: {[f.to_dict() for f in report.findings]}",
            )
            m = report.metrics
            self.assertEqual(m["pdf_version"], "1.7", slug)
            self.assertEqual(m["pdfuaid_part"], "1", slug)
            self.assertTrue(m["display_doc_title"], slug)
            self.assertTrue(m["lang"], slug)
            self.assertTrue(m["marked"], slug)
            self.assertTrue(m["has_struct_tree"], slug)
            self.assertGreater(m["outline_count"], 0, slug)
            self.assertEqual(m["type3_fonts"], [], slug)
            self.assertTrue(m["colorspaces"], f"Expected non-empty colorspaces for {slug}")

            reader = pypdf.PdfReader(str(pdf_path), strict=True)
            full_text = "\n".join((p.extract_text() or "") for p in reader.pages)
            self.assertNotIn("frac(", full_text, slug)
            self.assertNotIn("^", full_text, slug)

            root_obj = reader.trailer["/Root"].get_object()
            struct_root = root_obj["/StructTreeRoot"].get_object()
            roles: set[str] = set()
            alts: list[str] = []
            _walk_struct_tree(struct_root, set(), roles, alts)

            self.assertIn("/THead", roles, f"Missing /THead in struct tree roles: {sorted(roles)}")
            self.assertIn("/TBody", roles, f"Missing /TBody in struct tree roles: {sorted(roles)}")
            self.assertTrue(
                any("Square calibration marker" in a for a in alts),
                f"Missing figure /Alt in struct tree: {alts}",
            )
            self.assertGreaterEqual(len(alts), 2, f"Expected figure + math /Alt entries: {alts}")

            if shutil.which("pdffonts"):
                proc = subprocess.run(
                    ["pdffonts", str(pdf_path)], capture_output=True, text=True, check=True
                )
                self.assertNotIn("Type 3", proc.stdout, slug)
                self.assertIn("Atkinson", proc.stdout, slug)

    def test_typst_ua1_accessible_ear_first(self) -> None:
        md = (
            "# Accessible Acoustic Guide\n\n"
            "Sound travels through air at predictable speed.\n\n"
            "## Key Equations\n\n"
            "Inline ratio is $\\frac{a}{b}$.\n\n"
            "$$\n"
            "H = \\begin{bmatrix} 1 & 0 \\\\ 0 & 2 \\end{bmatrix} + \\frac{x^2}{y}\n"
            "$$\n\n"
            "## Calibration Table\n\n"
            "| Band | Level | Status |\n| --- | --- | --- |\n"
            "| Low | 60 dB | Ready |\n| Mid | 70 dB | Ready |\n\n"
            "## Reference Figure\n\n"
            "![Square calibration marker](diagram.png)\n\n"
            "> [!WARNING]\n> Keep playback level below hearing safety limits.\n\n"
            "## Audio-Tactile Visual Description\n\n"
            "Overview: calibration marker and two-band table. "
            "Values: Low is 60 dB, Mid is 70 dB. "
            "Presentation: sequential text layout with clear headings.\n"
        )
        self._render_and_verify_ua1("accessible-ear-first", md)

    def test_typst_ua1_systems_monograph(self) -> None:
        md = (
            "# Control Loop Monograph\n\n"
            "Feedback stabilizes plant output under bounded disturbance.\n\n"
            "## State Model\n\n"
            "Transfer gain is $\\frac{k}{s + a}$.\n\n"
            "$$\n"
            "A = \\begin{bmatrix} 0 & 1 \\\\ -2 & -3 \\end{bmatrix}\n"
            "$$\n\n"
            "## Stability Budget\n\n"
            "| Parameter | Value | Margin |\n| --- | --- | --- |\n"
            "| Gain | 1.2 | 6 dB |\n| Phase | 55 deg | Safe |\n\n"
            "## Test Figure\n\n"
            "![Square calibration marker](diagram.png)\n\n"
            "> [!CAUTION]\n> Limit actuator step size during tuning.\n"
        )
        self._render_and_verify_ua1("systems-monograph", md)

    def test_typst_pdf_2_0_xmp_dc_title_parses_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            typ_path = root / "pdf20.typ"
            pdf_path = root / "pdf20.pdf"
            typ_path.write_text(
                '#set document(title: "PDF 2.0 Title Test", author: "QA")\n'
                "Hello PDF 2.0.\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["typst", "compile", "--pdf-standard", "2.0", str(typ_path), str(pdf_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                self.skipTest(f"installed typst rejected --pdf-standard 2.0: {proc.stderr.strip()}")
            report = audit_pdf(pdf_path)
            self.assertEqual(report.metrics["pdf_version"], "2.0")
            self.assertEqual(report.metrics["title"], "PDF 2.0 Title Test")
            self.assertTrue(report.ok, f"PDF 2.0 audit failed: {[f.to_dict() for f in report.findings]}")

    def test_cli_rejects_ua2_and_chrome_override_for_ear_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "doc.md"
            md_path.write_text("# Title\n\nBody.\n", encoding="utf-8")

            p_ua2 = _run_py_cli(
                "render",
                str(md_path),
                "--preset",
                "systems-monograph",
                "--engine",
                "typst",
                "--pdf-standard",
                "ua-2",
                "-o",
                str(Path(tmp) / "out.pdf"),
            )
            self.assertEqual(p_ua2.returncode, int(ExitCode.USAGE), p_ua2.stderr)

            p_force = _run_py_cli(
                "render",
                str(md_path),
                "--preset",
                "accessible-ear-first",
                "--engine",
                "chrome",
                "-o",
                str(Path(tmp) / "out2.pdf"),
            )
            self.assertEqual(p_force.returncode, int(ExitCode.USAGE), p_force.stderr)

    def test_cli_render_typst_ear_first_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "ear_first.md"
            out_pdf = Path(tmp) / "ear_first.pdf"
            md_path.write_text(
                "# Acoustic Check\n\n"
                "Sound level is steady across the room.\n\n"
                "## Formula\n\n"
                "Ratio is $\\frac{V}{R}$.\n\n"
                "## Audio-Tactile Visual Description\n\n"
                "Overview: formula ratio. Values: V and R. Presentation: sequential text.\n",
                encoding="utf-8",
            )
            proc = _run_py_cli(
                "render",
                str(md_path),
                "--preset",
                "accessible-ear-first",
                "--engine",
                "typst",
                "-o",
                str(out_pdf),
            )
            self.assertEqual(proc.returncode, int(ExitCode.OK), proc.stdout + proc.stderr)
            self.assertTrue(out_pdf.is_file())
            report = audit_pdf(out_pdf, require_ua1=True)
            self.assertTrue(report.ok, [f.to_dict() for f in report.findings])


if __name__ == "__main__":
    unittest.main()
