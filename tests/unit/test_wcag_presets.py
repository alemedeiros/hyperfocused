"""Unit tests for WCAG 2.2 / APCA-W3 helpers, 8 built-in presets, alerts, and audit-theme."""

from __future__ import annotations

import io
import json
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib import resources
from pathlib import Path

import tests._support  # noqa: F401
from hyperfocused import cli
from hyperfocused.models import CalloutSpec, ExitCode
from hyperfocused.presets import list_presets, load_alerts, load_preset, resolve_typography
from hyperfocused.qa.theme_audit import audit_themes
from hyperfocused.qa.wcag import apca_lc, galliussi_ok, grayscale_diff, wcag_ratio
from hyperfocused.render.backend import resolve_engine

EXPECTED_PRESETS = [
    "accessible-ear-first",
    "dyslexia-zine",
    "executive-brief",
    "kids",
    "systems-monograph",
    "technical-guide",
    "teens",
    "workbench-howto",
]


class TestWcagHelpers(unittest.TestCase):
    def test_wcag_ratio_extremes_and_shorthand(self) -> None:
        self.assertAlmostEqual(wcag_ratio("#000000", "#FFFFFF"), 21.0, places=3)
        self.assertAlmostEqual(wcag_ratio("#FFFFFF", "#000000"), 21.0, places=3)
        self.assertAlmostEqual(wcag_ratio("#000", "#fff"), 21.0, places=3)
        self.assertAlmostEqual(wcag_ratio("#336699", "#336699"), 1.0, places=5)
        self.assertAlmostEqual(
            wcag_ratio("#1E293B", "#FFFFFF"),
            wcag_ratio("#FFFFFF", "#1E293B"),
            places=5,
        )
        with self.assertRaises(ValueError):
            wcag_ratio("not-a-hex", "#FFFFFF")

    def test_apca_lc_polarity_and_reference_values(self) -> None:
        bow = apca_lc("#000000", "#FFFFFF")
        wob = apca_lc("#FFFFFF", "#000000")
        self.assertGreater(bow, 105.0)
        self.assertLess(bow, 107.0)
        self.assertLess(wob, -106.0)
        self.assertGreater(wob, -109.0)
        self.assertEqual(apca_lc("#444444", "#444444"), 0.0)
        self.assertEqual(apca_lc("#777777", "#7A7A7A"), 0.0)

    def test_galliussi_spacing_table(self) -> None:
        cases = [
            (0.0, 0.0, True),
            (-0.01, 0.0, True),
            (0.05, 0.20, True),
            (0.05, 0.175, True),
            (0.05, 0.174, False),
            (0.10, 0.35, True),
            (0.10, 0.34, False),
        ]
        for letter_em, word_em, expected in cases:
            with self.subTest(letter_em=letter_em, word_em=word_em):
                self.assertEqual(galliussi_ok(letter_em, word_em), expected)

    def test_grayscale_diff(self) -> None:
        self.assertAlmostEqual(grayscale_diff("#000000", "#FFFFFF"), 100.0, places=2)
        self.assertAlmostEqual(grayscale_diff("#123456", "#123456"), 0.0, places=5)
        self.assertAlmostEqual(
            grayscale_diff("#FF0000", "#00FF00"),
            grayscale_diff("#00FF00", "#FF0000"),
            places=5,
        )
        self.assertGreater(grayscale_diff("#FF0000", "#00FF00"), 25.0)


class TestPresetsAndAlerts(unittest.TestCase):
    def test_list_presets_exact_eight(self) -> None:
        self.assertEqual(list_presets(), EXPECTED_PRESETS)

    def test_all_presets_use_bundled_atkinson_fonts(self) -> None:
        for slug in ["base", *EXPECTED_PRESETS]:
            with self.subTest(slug=slug):
                preset = load_preset(slug)
                self.assertEqual(preset.slug, slug)
                self.assertEqual(preset.typography.font_body, "Atkinson Hyperlegible Next")
                self.assertEqual(preset.typography.font_head, "Atkinson Hyperlegible Next")
                self.assertEqual(preset.typography.font_mono, "Atkinson Hyperlegible Mono")

    def test_alerts_toml_single_source_of_truth(self) -> None:
        alerts_res = resources.files("hyperfocused.presets").joinpath("alerts.toml")
        alerts_raw = tomllib.loads(alerts_res.read_text(encoding="utf-8"))["callout"]
        base_toml_res = (
            resources.files("hyperfocused.presets").joinpath("profiles").joinpath("base.toml")
        )
        base_toml_raw = tomllib.loads(base_toml_res.read_text(encoding="utf-8"))
        self.assertNotIn("callout", base_toml_raw)

        default_alerts = {c.kind: c for c in load_alerts()}
        base_alerts = {c.kind: c for c in load_preset("base").callouts}
        self.assertEqual(default_alerts, base_alerts)
        self.assertEqual(
            set(base_alerts.keys()),
            {"NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION", "DANGER", "NOTICE"},
        )
        self.assertEqual(len(alerts_raw), len(base_alerts))
        for item in alerts_raw:
            kind = item["kind"].upper()
            spec = base_alerts[kind]
            self.assertEqual(spec.fg, item["fg"])
            self.assertEqual(spec.bg, item["bg"])
            self.assertEqual(spec.border, item["border"])
            self.assertEqual(spec.icon, item["icon"])
            self.assertEqual(spec.safety_triangle, item["safety_triangle"])
            self.assertEqual(spec.sticky, item["sticky"])

        for hazard in ("WARNING", "CAUTION", "DANGER"):
            self.assertTrue(base_alerts[hazard].safety_triangle)
            self.assertTrue(base_alerts[hazard].sticky)
        for non_hazard in ("NOTE", "TIP", "IMPORTANT", "NOTICE"):
            self.assertFalse(base_alerts[non_hazard].safety_triangle)
            self.assertFalse(base_alerts[non_hazard].sticky)

    def test_workbench_howto_ansi_z535_callouts(self) -> None:
        preset = load_preset("workbench-howto")
        self.assertEqual(preset.page.inner_gutter_mm, 22.0)
        self.assertEqual(preset.page.outer_gutter_mm, 13.0)
        self.assertEqual(preset.editorial.safety_standard, "ansi-z535.6")
        callouts = {c.kind: c for c in preset.callouts}

        expected = {
            "DANGER": ("#FFFFFF", "#B91C1C", "#18181B", "#FEF2F2", True, True),
            "WARNING": ("#FFFFFF", "#C2410C", "#18181B", "#FFF7ED", True, True),
            "CAUTION": ("#111827", "#FACC15", "#18181B", "#FEFCE8", True, True),
            "NOTICE": ("#FFFFFF", "#1D4ED8", "#18181B", "#EFF6FF", False, False),
        }
        for kind, (bfg, bbg, fg, bg, tri, sticky) in expected.items():
            with self.subTest(kind=kind):
                c = callouts[kind]
                self.assertEqual(c.badge_fg, bfg)
                self.assertEqual(c.badge_bg, bbg)
                self.assertEqual(c.fg, fg)
                self.assertEqual(c.bg, bg)
                self.assertEqual(c.border, "#111827")
                self.assertEqual(c.border_width_pt, 1.5)
                self.assertEqual(c.safety_triangle, tri)
                self.assertEqual(c.sticky, sticky)

        # Explicitly guard against the #181827 typo for CAUTION body fg
        self.assertNotEqual(callouts["CAUTION"].fg, "#181827")

    def test_specialized_preset_contracts(self) -> None:
        tech = load_preset("technical-guide")
        self.assertTrue(tech.editorial.ban_audit_tokens)

        mono = load_preset("systems-monograph")
        self.assertEqual(mono.editorial.words_min, 450)
        self.assertEqual(mono.editorial.words_max, 800)
        self.assertEqual(mono.editorial.max_para_lines, 3)

        dys = load_preset("dyslexia-zine")
        self.assertTrue(dys.page.full_bleed_bg)
        self.assertEqual(dys.typography.letter_em, 0.05)
        self.assertEqual(dys.typography.word_em, 0.20)
        self.assertTrue(galliussi_ok(dys.typography.letter_em, dys.typography.word_em))
        self.assertEqual(dys.palette["bold_anchor"], "#942722")
        self.assertEqual(dys.editorial.forbid, ["math"])
        self.assertEqual(dys.editorial.max_table_cols_warn, 3)
        self.assertEqual(dys.editorial.bold_anchor_min_words, 12)

        kids = load_preset("kids")
        self.assertTrue(kids.page.full_bleed_bg)
        self.assertEqual(kids.editorial.activity_heading, "Try It Yourself!")
        self.assertTrue(kids.editorial.kids_hazard_check)
        self.assertEqual(kids.editorial.forbid, ["math"])

        teens = load_preset("teens")
        self.assertEqual(teens.editorial.require_sections, ["How Do We Know?"])
        teens_callouts = {c.kind: c for c in teens.callouts}
        self.assertIn("HOW-DO-WE-KNOW", teens_callouts)
        self.assertEqual(teens_callouts["HOW-DO-WE-KNOW"].title_match, "How Do We Know?")
        self.assertEqual(teens_callouts["HOW-DO-WE-KNOW"].block_role, "methodology")

        ear = load_preset("accessible-ear-first")
        self.assertEqual(ear.engine.default, "typst")
        self.assertEqual(ear.engine.enforce, "typst")
        self.assertEqual(ear.engine.pdf_standard, "ua-1")
        self.assertEqual(resolve_engine(ear), "typst")
        with self.assertRaises(ValueError):
            resolve_engine(ear, cli_engine="chrome")
        self.assertTrue(ear.editorial.no_italics)
        self.assertTrue(ear.editorial.no_spatial_color_only)
        self.assertTrue(ear.editorial.atvd_required)
        self.assertEqual(ear.editorial.max_para_lines, 2)
        ear_callouts = {c.kind: c for c in ear.callouts}
        self.assertIn("AUDIO-TACTILE", ear_callouts)
        self.assertEqual(ear_callouts["AUDIO-TACTILE"].block_role, "accessible-longdesc")

        exec_b = load_preset("executive-brief")
        self.assertEqual(exec_b.editorial.words_max, 900)
        self.assertEqual(exec_b.editorial.max_kpis, 4)
        self.assertEqual(exec_b.editorial.max_matrix_dim, 4)
        self.assertEqual(exec_b.editorial.max_pages_advisory, 2)

    def test_density_large_print_medium_matrix(self) -> None:
        matrix = [
            ("accessible-ear-first", "screen", "compact", False, 12.0),
            ("accessible-ear-first", "screen", "standard", False, 14.0),
            ("accessible-ear-first", "screen", "airy", False, 14.5),
            ("accessible-ear-first", "screen", "standard", True, 18.0),
            ("accessible-ear-first", "print", "standard", False, 14.0),
            ("technical-guide", "screen", "standard", False, 10.0),
            ("technical-guide", "print", "standard", False, 10.5),
            ("technical-guide", "print", "compact", False, 9.9),
            ("technical-guide", "screen", "airy", False, 10.5),
            ("technical-guide", "screen", "standard", True, 12.5),
            ("dyslexia-zine", "screen", "standard", False, 12.0),
            ("dyslexia-zine", "screen", "compact", False, 11.4),
            ("dyslexia-zine", "screen", "airy", False, 12.5),
        ]
        for slug, medium, density, large_print, expected_pt in matrix:
            with self.subTest(slug=slug, medium=medium, density=density, large_print=large_print):
                preset = load_preset(slug)
                resolved = resolve_typography(
                    preset,
                    medium=medium,
                    density=density,
                    large_print=large_print,
                )
                self.assertAlmostEqual(resolved.base_pt, expected_pt, places=2)

        ear = load_preset("accessible-ear-first")
        for bad_density in ("compact", "airy"):
            with self.assertRaises(ValueError):
                resolve_typography(ear, density=bad_density, large_print=True)


class TestThemeAudit(unittest.TestCase):
    def test_all_builtin_presets_and_alerts_pass(self) -> None:
        report = audit_themes(strict=True)
        self.assertTrue(report.ok, f"Unexpected findings: {report.findings}")
        self.assertEqual(report.metrics["presets_checked"], 8)
        self.assertEqual(report.metrics["alerts_checked"], 7)
        self.assertEqual(report.findings, [])

    def test_detects_wcag_apca_badge_and_galliussi_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "profiles"
            pdir.mkdir()
            (pdir / "bad-preset.toml").write_text(
                'schema_version = 1\n'
                'slug = "bad-preset"\n'
                'extends = "base"\n'
                '[typography]\n'
                'letter_em = 0.10\n'
                'word_em = 0.20\n'
                '[palette]\n'
                'muted = "#CCCCCC"\n',
                encoding="utf-8",
            )
            bad_callout = CalloutSpec(
                kind="CUSTOM-BAD",
                label="Bad",
                fg="#888888",
                bg="#999999",
                border="#909090",
                badge_fg="#CCCCCC",
                badge_bg="#DDDDDD",
            )
            report = audit_themes(
                ["bad-preset"],
                profiles_dir=pdir,
                extra_callouts=[bad_callout],
                include_alerts=False,
            )
            self.assertFalse(report.ok)
            rule_ids = {f.rule_id for f in report.findings}
            self.assertIn("HF-THEME-WCAG", rule_ids)
            self.assertIn("HF-THEME-APCA", rule_ids)
            self.assertIn("HF-THEME-GALLIUSSI", rule_ids)

    def test_cli_json_and_manifest_override(self) -> None:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            code = cli.main(["audit-theme", "--json"])
        self.assertEqual(code, int(ExitCode.OK))
        payload = json.loads(stdout_buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["metrics"]["presets_checked"], 8)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "profiles"
            pdir.mkdir()
            (pdir / "custom-good.toml").write_text(
                'schema_version = 1\n'
                'slug = "custom-good"\n'
                'extends = "base"\n',
                encoding="utf-8",
            )
            manifest = root / "hyperfocused.toml"
            manifest.write_text(
                'schema_version = 1\n'
                '[project]\n'
                'slug = "demo"\n'
                'title = "Demo"\n'
                '[[callouts]]\n'
                'kind = "FIELD-NOTE"\n'
                'label = "Field Note"\n'
                'fg = "#1E3A8A"\n'
                'bg = "#EFF6FF"\n'
                'border = "#1D4ED8"\n',
                encoding="utf-8",
            )
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                code = cli.main(
                    ["audit-theme", "custom-good", "--manifest", str(manifest), "--json"]
                )
            self.assertEqual(code, int(ExitCode.OK))
            payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(payload["metrics"]["custom_callouts_checked"], 1)


if __name__ == "__main__":
    unittest.main()
