"""Unit tests for `hyperfocused doctor` and bundled font SHA-256 verification."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import tests._support  # noqa: F401
from hyperfocused import cli
from hyperfocused.doctor import (
    BUNDLED_FONT_MANIFEST,
    UPSTREAM_FONT_COMMITS,
    default_fonts_dir,
    run_doctor,
    verify_bundled_fonts,
)
from hyperfocused.models import ExitCode


def _make_fake_which(available: set[str]):
    def _which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in available else None

    return _which


def _make_fake_run(versions: dict[str, tuple[int, str]]):
    def _run(cmd: list[str]) -> tuple[int, str]:
        exe = Path(cmd[0]).name
        return versions.get(exe, (0, f"{exe} 1.0.0"))

    return _run


class TestDoctor(unittest.TestCase):
    def test_bundled_font_manifest_verified_on_disk(self) -> None:
        self.assertEqual(len(BUNDLED_FONT_MANIFEST), 8)
        self.assertEqual(
            UPSTREAM_FONT_COMMITS["googlefonts/atkinson-hyperlegible-next"],
            "7925f50f649b3813257faf2f4c0b381011f434f1",
        )
        self.assertEqual(
            UPSTREAM_FONT_COMMITS["googlefonts/atkinson-hyperlegible-next-mono"],
            "154d50362016cc3e873eb21d242cd0772384c8f9",
        )
        res = verify_bundled_fonts()
        self.assertTrue(res["ok"], f"Bundled font check failed: {res}")
        self.assertEqual(res["count"], 8)

    def test_corrupted_or_missing_font_fails_core(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = Path(tmp) / "fonts"
            shutil.copytree(default_fonts_dir(), copy_dir)
            target = copy_dir / "AtkinsonHyperlegibleNext-Regular.ttf"
            raw = bytearray(target.read_bytes())
            raw[0] ^= 0xFF
            target.write_bytes(bytes(raw))

            font_res = verify_bundled_fonts(copy_dir)
            self.assertFalse(font_res["ok"])
            self.assertEqual(
                font_res["files"]["AtkinsonHyperlegibleNext-Regular.ttf"]["reason"],
                "checksum_or_size_mismatch",
            )

            (copy_dir / "OFL-AtkinsonHyperlegibleMono.txt").unlink()
            code, report = run_doctor(
                fonts_dir=copy_dir,
                env={},
                which_fn=_make_fake_which({"google-chrome", "typst", "rsvg-convert"}),
                exists_fn=lambda _p: False,
                has_module_fn=lambda _m: True,
                run_fn=_make_fake_run({"typst": (0, "typst 0.15.1")}),
                python_version=(3, 12, 0),
            )
            self.assertEqual(code, ExitCode.MISSING_DEP)
            self.assertIn("fonts", report["core_failures"])

    def test_core_failures_exit_3(self) -> None:
        base_kwargs = {
            "env": {},
            "which_fn": _make_fake_which({"google-chrome", "typst", "rsvg-convert"}),
            "exists_fn": lambda _p: False,
            "has_module_fn": lambda _m: True,
            "run_fn": _make_fake_run({"typst": (0, "typst 0.15.1")}),
            "python_version": (3, 12, 0),
        }

        code_py, rep_py = run_doctor(**{**base_kwargs, "python_version": (3, 10, 9)})
        self.assertEqual(code_py, ExitCode.MISSING_DEP)
        self.assertIn("python", rep_py["core_failures"])

        code_mod, rep_mod = run_doctor(
            **{**base_kwargs, "has_module_fn": lambda m: m != "markdown_it"}
        )
        self.assertEqual(code_mod, ExitCode.MISSING_DEP)
        self.assertIn("markdown_it", rep_mod["core_failures"])

        code_typst, rep_typst = run_doctor(
            **{**base_kwargs, "run_fn": _make_fake_run({"typst": (0, "typst 0.14.1")})}
        )
        self.assertEqual(code_typst, ExitCode.MISSING_DEP)
        self.assertEqual(rep_typst["checks"]["typst"]["reason"], "version_too_old")

    def test_typst_minimum_version_accepted(self) -> None:
        code, report = run_doctor(
            env={},
            which_fn=_make_fake_which({"google-chrome", "typst", "rsvg-convert"}),
            exists_fn=lambda _p: False,
            has_module_fn=lambda _m: True,
            run_fn=_make_fake_run({"typst": (0, "typst 0.14.2 (abcdef)")}),
            python_version=(3, 11, 0),
        )
        self.assertEqual(code, ExitCode.OK)
        self.assertTrue(report["checks"]["typst"]["ok"])

    def test_chrome_bin_env_override(self) -> None:
        code, report = run_doctor(
            env={"CHROME_BIN": "/custom/bin/chrome-canary"},
            which_fn=_make_fake_which({"typst", "rsvg-convert"}),
            exists_fn=lambda p: p == "/custom/bin/chrome-canary",
            has_module_fn=lambda _m: True,
            run_fn=_make_fake_run(
                {
                    "chrome-canary": (0, "Google Chrome 130.0.0.0"),
                    "typst": (0, "typst 0.15.1"),
                }
            ),
            python_version=(3, 12, 0),
        )
        self.assertEqual(code, ExitCode.OK)
        self.assertEqual(report["checks"]["chrome"]["path"], "/custom/bin/chrome-canary")

    def test_chrome_discovery_uses_shared_helper(self) -> None:
        with mock.patch(
            "hyperfocused.doctor.discover_chrome_binary",
            return_value="/shared/bin/chromium",
        ) as patched:
            code, report = run_doctor(
                env={"CHROME_BIN": "/shared/bin/chromium"},
                which_fn=_make_fake_which({"typst", "rsvg-convert"}),
                exists_fn=lambda _p: False,
                has_module_fn=lambda _m: True,
                run_fn=_make_fake_run(
                    {
                        "chromium": (0, "Chromium 130.0.0.0"),
                        "typst": (0, "typst 0.15.1"),
                    }
                ),
                python_version=(3, 12, 0),
            )
        patched.assert_called_once()
        self.assertEqual(code, ExitCode.OK)
        self.assertEqual(report["checks"]["chrome"]["path"], "/shared/bin/chromium")

    def test_optional_missing_soft_warn_vs_strict_external(self) -> None:
        kwargs = {
            "env": {},
            "which_fn": _make_fake_which({"google-chrome", "typst", "rsvg-convert"}),
            "exists_fn": lambda _p: False,
            "has_module_fn": lambda _m: True,
            "run_fn": _make_fake_run({"typst": (0, "typst 0.15.1")}),
            "python_version": (3, 12, 0),
        }
        code_soft, rep_soft = run_doctor(strict_external=False, **kwargs)
        self.assertEqual(code_soft, ExitCode.OK)
        self.assertTrue(rep_soft["ok"])
        self.assertEqual(rep_soft["optional_failures"], ["verapdf", "vale", "mmdc"])

        code_strict, rep_strict = run_doctor(strict_external=True, **kwargs)
        self.assertEqual(code_strict, ExitCode.EXTERNAL_FAIL)
        self.assertFalse(rep_strict["ok"])

        code_all, rep_all = run_doctor(
            strict_external=True,
            env={},
            which_fn=_make_fake_which(
                {"google-chrome", "typst", "rsvg-convert", "verapdf", "vale", "mmdc"}
            ),
            exists_fn=lambda _p: False,
            has_module_fn=lambda _m: True,
            run_fn=_make_fake_run({"typst": (0, "typst 0.15.1")}),
            python_version=(3, 12, 0),
        )
        self.assertEqual(code_all, ExitCode.OK)
        self.assertTrue(rep_all["ok"])
        self.assertEqual(rep_all["optional_failures"], [])

    def test_cli_doctor_json(self) -> None:
        stdout_buf = io.StringIO()
        fake_report = {
            "tool": "doctor",
            "ok": True,
            "exit_code": 0,
            "strict_external": False,
            "core_failures": [],
            "optional_failures": [],
            "checks": {},
        }
        with (
            mock.patch("hyperfocused.doctor.run_doctor", return_value=(ExitCode.OK, fake_report)),
            redirect_stdout(stdout_buf),
        ):
            code = cli.main(["doctor", "--json"])
        self.assertEqual(code, int(ExitCode.OK))
        payload = json.loads(stdout_buf.getvalue())
        self.assertEqual(payload["tool"], "doctor")
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
