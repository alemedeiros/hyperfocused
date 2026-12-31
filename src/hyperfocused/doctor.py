"""`hyperfocused doctor` — environment, font integrity, and external tool probe."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from hyperfocused.models import ExitCode
from hyperfocused.render.chrome import discover_chrome_binary

MIN_PYTHON = (3, 11)
MIN_TYPST_VERSION = (0, 14, 2)
SUBPROCESS_TIMEOUT_SEC = 10

UPSTREAM_FONT_COMMITS: dict[str, str] = {
    "googlefonts/atkinson-hyperlegible-next": "7925f50f649b3813257faf2f4c0b381011f434f1",
    "googlefonts/atkinson-hyperlegible-next-mono": "154d50362016cc3e873eb21d242cd0772384c8f9",
}

BUNDLED_FONT_MANIFEST: dict[str, tuple[int, str]] = {
    "AtkinsonHyperlegibleNext-Regular.ttf": (
        65068,
        "88ed5c31a71584c7772963b02d04bef1eb7e3d2e9c8b9cb204339b1f82cf432c",
    ),
    "AtkinsonHyperlegibleNext-Bold.ttf": (
        66792,
        "994414047df66bb4998d01c1cb1eeb4a2ddc4622d1aa56bbb8adbeca7645b041",
    ),
    "AtkinsonHyperlegibleNext-Italic.ttf": (
        69812,
        "b7f8f03ceb28ebadb2de2332b2e869a00e8dbfb5c8e00fdbb06385770c8227e7",
    ),
    "AtkinsonHyperlegibleNext-BoldItalic.ttf": (
        71456,
        "c2d3c596b54d1565ca20d383cdfb127b50b18b500b85a774fd07d4d976cd018b",
    ),
    "AtkinsonHyperlegibleMono-Regular.ttf": (
        52020,
        "2c9a7b9fabebd5c746a808d8a1ef2f52e618850caad6ec4fd9f5c48f56e1c1af",
    ),
    "AtkinsonHyperlegibleMono-Bold.ttf": (
        53544,
        "51ad68fafd7ec68051f64983c9c23182a7084268b5cdb0a154dbd53ade079da6",
    ),
    "OFL-AtkinsonHyperlegibleNext.txt": (
        4431,
        "aca6a428580965d2297d1b718042dd427c2a9443ece3b0d02d758e161e0c4030",
    ),
    "OFL-AtkinsonHyperlegibleMono.txt": (
        4436,
        "1ebb31cf7393164f20d10c1d48406cddb5314feff8465531cf1e4ba37e9dd740",
    ),
}

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_OPTIONAL_TOOLS = ("verapdf", "vale", "mmdc")


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "doctor",
        help="Verify Python runtime, dependencies, bundled font SHA-256s, and external tools.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--strict-external",
        action="store_true",
        help="Exit 4 if any optional external tool (verapdf, vale, mmdc) is missing.",
    )


def default_fonts_dir() -> Path:
    return Path(__file__).resolve().parent / "assets" / "fonts"


def verify_bundled_fonts(fonts_dir: Path | None = None) -> dict[str, Any]:
    """Verify all 8 bundled font and OFL files by byte size and SHA-256."""
    target = default_fonts_dir() if fonts_dir is None else Path(fonts_dir)
    details: dict[str, dict[str, Any]] = {}
    all_ok = True

    for filename, (expected_size, expected_sha) in BUNDLED_FONT_MANIFEST.items():
        fpath = target / filename
        if not fpath.is_file():
            all_ok = False
            details[filename] = {
                "ok": False,
                "reason": "missing",
                "expected_size": expected_size,
                "expected_sha256": expected_sha,
            }
            continue
        data = fpath.read_bytes()
        actual_size = len(data)
        actual_sha = hashlib.sha256(data).hexdigest()
        ok = actual_size == expected_size and actual_sha == expected_sha
        if not ok:
            all_ok = False
        details[filename] = {
            "ok": ok,
            "size": actual_size,
            "expected_size": expected_size,
            "sha256": actual_sha,
            "expected_sha256": expected_sha,
            "reason": "ok" if ok else "checksum_or_size_mismatch",
        }

    return {
        "ok": all_ok,
        "core": True,
        "path": str(target),
        "count": len(BUNDLED_FONT_MANIFEST),
        "upstream_commits": dict(UPSTREAM_FONT_COMMITS),
        "files": details,
    }


def _default_has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _default_run_version(cmd: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    output = (proc.stdout or proc.stderr or "").strip()
    return proc.returncode, output.splitlines()[0] if output else ""


def _parse_semver(text: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.search(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _find_chrome(
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    exists_fn: Callable[[str], bool],
) -> str | None:
    return discover_chrome_binary(env=env, which_fn=which_fn, exists_fn=exists_fn)


def _find_typst(
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    exists_fn: Callable[[str], bool],
) -> str | None:
    typst_env = env.get("TYPST_BIN", "").strip()
    if typst_env and (exists_fn(typst_env) or which_fn(typst_env)):
        return typst_env
    return which_fn("typst")


def run_doctor(
    *,
    strict_external: bool = False,
    fonts_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    exists_fn: Callable[[str], bool] = os.path.isfile,
    has_module_fn: Callable[[str], bool] = _default_has_module,
    run_fn: Callable[[list[str]], tuple[int, str]] = _default_run_version,
    python_version: tuple[int, ...] | None = None,
) -> tuple[ExitCode, dict[str, Any]]:
    """Run all core and optional environment checks and return `(exit_code, report)`."""
    proc_env = os.environ if env is None else env
    py_ver = tuple(sys.version_info[:3]) if python_version is None else tuple(python_version[:3])
    py_ok = py_ver[:2] >= MIN_PYTHON

    checks: dict[str, dict[str, Any]] = {}
    checks["python"] = {
        "ok": py_ok,
        "core": True,
        "version": ".".join(str(v) for v in py_ver),
        "required": f">={MIN_PYTHON[0]}.{MIN_PYTHON[1]}",
    }

    for mod_name in ("markdown_it", "pypdf"):
        present = has_module_fn(mod_name)
        checks[mod_name] = {
            "ok": present,
            "core": True,
            "reason": "ok" if present else "missing_module",
        }

    checks["fonts"] = verify_bundled_fonts(fonts_dir)

    chrome_bin = _find_chrome(proc_env, which_fn, exists_fn)
    if chrome_bin:
        rc, ver_line = run_fn([chrome_bin, "--version"])
        checks["chrome"] = {
            "ok": rc == 0,
            "core": True,
            "path": chrome_bin,
            "version": ver_line,
            "reason": "ok" if rc == 0 else "version_probe_failed",
        }
    else:
        checks["chrome"] = {
            "ok": False,
            "core": True,
            "path": "",
            "version": "",
            "reason": "not_found",
        }

    typst_bin = _find_typst(proc_env, which_fn, exists_fn)
    if typst_bin:
        rc, ver_line = run_fn([typst_bin, "--version"])
        parsed = _parse_semver(ver_line) if rc == 0 else None
        ver_ok = parsed is not None and parsed >= MIN_TYPST_VERSION
        reason = "ok" if ver_ok else ("version_probe_failed" if rc != 0 else "version_too_old")
        checks["typst"] = {
            "ok": ver_ok,
            "core": True,
            "path": typst_bin,
            "version": ver_line,
            "required": f">={'.'.join(str(v) for v in MIN_TYPST_VERSION)}",
            "reason": reason,
        }
    else:
        checks["typst"] = {
            "ok": False,
            "core": True,
            "path": "",
            "version": "",
            "required": f">={'.'.join(str(v) for v in MIN_TYPST_VERSION)}",
            "reason": "not_found",
        }

    rsvg_bin = which_fn("rsvg-convert")
    if rsvg_bin:
        rc, ver_line = run_fn([rsvg_bin, "--version"])
        checks["rsvg-convert"] = {
            "ok": rc == 0,
            "core": True,
            "path": rsvg_bin,
            "version": ver_line,
            "reason": "ok" if rc == 0 else "version_probe_failed",
        }
    else:
        checks["rsvg-convert"] = {
            "ok": False,
            "core": True,
            "path": "",
            "version": "",
            "reason": "not_found",
        }

    for tool in _OPTIONAL_TOOLS:
        tool_bin = which_fn(tool)
        if tool_bin:
            rc, ver_line = run_fn([tool_bin, "--version"])
            checks[tool] = {
                "ok": rc == 0,
                "core": False,
                "path": tool_bin,
                "version": ver_line,
                "reason": "ok" if rc == 0 else "version_probe_failed",
            }
        else:
            checks[tool] = {
                "ok": False,
                "core": False,
                "path": "",
                "version": "",
                "reason": "not_found",
            }

    core_failures = [name for name, info in checks.items() if info["core"] and not info["ok"]]
    optional_failures = [
        name for name, info in checks.items() if not info["core"] and not info["ok"]
    ]

    if core_failures:
        code = ExitCode.MISSING_DEP
        ok = False
    elif optional_failures and strict_external:
        code = ExitCode.EXTERNAL_FAIL
        ok = False
    else:
        code = ExitCode.OK
        ok = True

    report = {
        "tool": "doctor",
        "ok": ok,
        "exit_code": int(code),
        "strict_external": strict_external,
        "core_failures": core_failures,
        "optional_failures": optional_failures,
        "checks": checks,
    }
    return code, report


def run(args: argparse.Namespace) -> int:
    code, report = run_doctor(strict_external=bool(getattr(args, "strict_external", False)))
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
    else:
        status = "OK" if report["ok"] else "FAIL"
        print(f"hyperfocused doctor: {status} (exit={int(code)})")
        for name, info in report["checks"].items():
            kind = "core" if info["core"] else "optional"
            mark = "OK" if info["ok"] else ("MISS" if info["core"] else "WARN")
            detail = info.get("version") or info.get("reason") or ""
            print(f"  [{mark}] {name} ({kind}): {detail}")
    return int(code)
