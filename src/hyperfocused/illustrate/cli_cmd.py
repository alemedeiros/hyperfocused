"""`hyperfocused illustrate` subcommand: safe SVG-to-PNG rendering and image verification."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

from hyperfocused.models import AuditReport, ExitCode, Finding, Severity
from hyperfocused.svgsafe import SvgSafetyError, sanitize_svg

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SOI = b"\xff\xd8"
_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2})
_JPEG_STANDALONE_MARKERS = frozenset({0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8})
_DUAL_PAIR_RE = re.compile(r"^(?P<stem>.+)_(?P<role>concept|computed)\.(?P<ext>jpg|jpeg|png)$", re.IGNORECASE)
_SVG2PNG_TIMEOUT_SECONDS = 30
_MAX_RENDER_WIDTH = 32768


class ImageHeaderError(ValueError):
    """Raised when an image file fails header or integrity checks."""


def _open_regular_nofollow(path: Path) -> bytes:
    """Reject symlinks and non-regular files, then read all bytes safely."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ImageHeaderError(f"Cannot stat file {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise ImageHeaderError(f"Refusing symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ImageHeaderError(f"Not a regular file: {path}")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ImageHeaderError(f"Cannot open file {path}: {exc}") from exc

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise ImageHeaderError(f"Not a regular file: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_png_dimensions(data: bytes) -> tuple[int, int]:
    """Validate PNG header and return (width, height) using stdlib struct."""
    if len(data) < 24:
        raise ImageHeaderError("PNG data truncated before IHDR dimensions")
    if data[:8] != _PNG_SIGNATURE:
        raise ImageHeaderError("Invalid PNG signature")
    ihdr_len = struct.unpack(">I", data[8:12])[0]
    if ihdr_len < 13 or data[12:16] != b"IHDR":
        raise ImageHeaderError("Invalid PNG IHDR chunk")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        raise ImageHeaderError(f"Invalid PNG dimensions: {width}x{height}")
    return width, height


def read_jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Scan JPEG markers for SOF0/SOF1/SOF2 and return (width, height)."""
    size = len(data)
    if size < 4 or data[:2] != _JPEG_SOI:
        raise ImageHeaderError("Invalid JPEG SOI signature")
    pos = 2
    while pos < size:
        if data[pos] != 0xFF:
            raise ImageHeaderError(f"Expected JPEG marker prefix at offset {pos}")
        while pos < size and data[pos] == 0xFF:
            pos += 1
        if pos >= size:
            raise ImageHeaderError("Truncated JPEG marker")
        marker = data[pos]
        pos += 1
        if marker in _JPEG_STANDALONE_MARKERS:
            continue
        if marker == 0xD9:  # EOI
            raise ImageHeaderError("JPEG ended before SOF marker")
        if marker == 0xDA:  # SOS
            raise ImageHeaderError("JPEG scan started before SOF marker")
        if pos + 2 > size:
            raise ImageHeaderError("Truncated JPEG segment length")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > size:
            raise ImageHeaderError("Invalid JPEG segment length")
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7:
                raise ImageHeaderError("Truncated JPEG SOF segment")
            height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
            if width <= 0 or height <= 0:
                raise ImageHeaderError(f"Invalid JPEG dimensions: {width}x{height}")
            return width, height
        pos += seg_len
    raise ImageHeaderError("No JPEG SOF0/SOF2 marker found")


def inspect_image(path: Path) -> dict[str, Any]:
    """Validate a single PNG or JPEG file without following symlinks."""
    data = _open_regular_nofollow(path)
    nbytes = len(data)
    if nbytes == 0:
        raise ImageHeaderError(f"Zero-byte image file: {path}")

    if data.startswith(_PNG_SIGNATURE):
        fmt = "png"
        width, height = read_png_dimensions(data)
    elif data.startswith(_JPEG_SOI):
        fmt = "jpeg"
        width, height = read_jpeg_dimensions(data)
    else:
        raise ImageHeaderError(f"Unsupported or corrupt image header: {path}")

    return {
        "path": str(path),
        "format": fmt,
        "width": width,
        "height": height,
        "bytes": nbytes,
    }


def render_svg_to_png(
    in_svg: Path,
    out_png: Path,
    width: int = 1600,
    *,
    timeout: int = _SVG2PNG_TIMEOUT_SECONDS,
) -> tuple[ExitCode, AuditReport]:
    """Sanitize an SVG and render it to PNG via rsvg-convert over stdin."""
    findings: list[Finding] = []
    if isinstance(width, bool) or width < 1 or width > _MAX_RENDER_WIDTH:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-WIDTH",
                severity=Severity.ERROR,
                message=f"Render width must be between 1 and {_MAX_RENDER_WIDTH}, got {width}",
                path=str(in_svg),
            )
        )
        return ExitCode.USAGE, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)

    try:
        raw_svg = _open_regular_nofollow(in_svg)
    except ImageHeaderError as exc:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-INPUT",
                severity=Severity.ERROR,
                message=str(exc),
                path=str(in_svg),
            )
        )
        return ExitCode.FAIL, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)

    try:
        sanitized = sanitize_svg(raw_svg)
    except SvgSafetyError as exc:
        findings.append(
            Finding(
                rule_id="HF-SVG-UNSAFE",
                severity=Severity.ERROR,
                message=str(exc),
                path=str(in_svg),
            )
        )
        return ExitCode.FAIL, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)

    if os.path.lexists(out_png):
        out_st = os.lstat(out_png)
        if stat.S_ISLNK(out_st.st_mode):
            findings.append(
                Finding(
                    rule_id="HF-ILLUS-SYMLINK",
                    severity=Severity.ERROR,
                    message=f"Refusing to overwrite symlink output: {out_png}",
                    path=str(out_png),
                )
            )
            return ExitCode.FAIL, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)
        if stat.S_ISDIR(out_st.st_mode):
            findings.append(
                Finding(
                    rule_id="HF-ILLUS-OUTPUT",
                    severity=Severity.ERROR,
                    message=f"Output path is a directory: {out_png}",
                    path=str(out_png),
                )
            )
            return ExitCode.FAIL, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)

    rsvg_bin = shutil.which("rsvg-convert")
    if rsvg_bin is None:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-MISSING-DEP",
                severity=Severity.ERROR,
                message="rsvg-convert binary not found on PATH",
                path=str(in_svg),
            )
        )
        return (
            ExitCode.MISSING_DEP,
            AuditReport(tool="illustrate-svg2png", ok=False, findings=findings),
        )

    out_png.parent.mkdir(parents=True, exist_ok=True)
    resolved_out = out_png.resolve()
    cmd = [
        rsvg_bin,
        "-w",
        str(int(width)),
        "-f",
        "png",
        "--no-keep-image-data",
        "-o",
        str(resolved_out),
        "--",
        "-",
    ]

    try:
        proc = subprocess.run(
            cmd,
            input=sanitized,
            capture_output=True,
            shell=False,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-TIMEOUT",
                severity=Severity.ERROR,
                message=f"rsvg-convert timed out after {timeout}s",
                path=str(in_svg),
            )
        )
        return (
            ExitCode.EXTERNAL_FAIL,
            AuditReport(tool="illustrate-svg2png", ok=False, findings=findings),
        )
    except OSError as exc:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-EXEC",
                severity=Severity.ERROR,
                message=f"Failed to execute rsvg-convert: {exc}",
                path=str(in_svg),
            )
        )
        return (
            ExitCode.EXTERNAL_FAIL,
            AuditReport(tool="illustrate-svg2png", ok=False, findings=findings),
        )

    if proc.returncode != 0:
        stderr_txt = proc.stderr.decode("utf-8", errors="replace").strip()
        findings.append(
            Finding(
                rule_id="HF-ILLUS-RSVG-FAIL",
                severity=Severity.ERROR,
                message=f"rsvg-convert exited with {proc.returncode}: {stderr_txt}",
                path=str(in_svg),
            )
        )
        return (
            ExitCode.EXTERNAL_FAIL,
            AuditReport(tool="illustrate-svg2png", ok=False, findings=findings),
        )

    try:
        out_data = _open_regular_nofollow(resolved_out)
        if not out_data:
            raise ImageHeaderError("Rendered PNG is empty")
        out_w, out_h = read_png_dimensions(out_data)
    except ImageHeaderError as exc:
        findings.append(
            Finding(
                rule_id="HF-ILLUS-BAD-OUTPUT",
                severity=Severity.ERROR,
                message=f"Rendered PNG validation failed: {exc}",
                path=str(resolved_out),
            )
        )
        return ExitCode.FAIL, AuditReport(tool="illustrate-svg2png", ok=False, findings=findings)

    return (
        ExitCode.OK,
        AuditReport(
            tool="illustrate-svg2png",
            ok=True,
            findings=findings,
            metrics={
                "output": str(resolved_out),
                "width": out_w,
                "height": out_h,
                "bytes": len(out_data),
            },
        ),
    )


def verify_images(
    paths: list[Path],
    *,
    dual_pair: bool = False,
    min_width: int = 0,
    max_bytes: int = 0,
) -> tuple[ExitCode, AuditReport]:
    """Verify image files via pure-stdlib PNG/JPEG header checks and optional dual-pair rules."""
    findings: list[Finding] = []
    verified: list[dict[str, Any]] = []
    pair_groups: dict[tuple[Path, str], dict[str, list[Path]]] = {}

    for path in paths:
        try:
            info = inspect_image(path)
        except ImageHeaderError as exc:
            findings.append(
                Finding(
                    rule_id="HF-ILLUS-IMAGE",
                    severity=Severity.ERROR,
                    message=str(exc),
                    path=str(path),
                )
            )
            continue

        if min_width > 0 and info["width"] < min_width:
            findings.append(
                Finding(
                    rule_id="HF-ILLUS-MIN-WIDTH",
                    severity=Severity.ERROR,
                    message=f"Image width {info['width']}px is below minimum {min_width}px",
                    path=str(path),
                )
            )
        if max_bytes > 0 and info["bytes"] > max_bytes:
            findings.append(
                Finding(
                    rule_id="HF-ILLUS-MAX-BYTES",
                    severity=Severity.ERROR,
                    message=f"Image size {info['bytes']}B exceeds maximum {max_bytes}B",
                    path=str(path),
                )
            )

        if dual_pair:
            match = _DUAL_PAIR_RE.match(path.name)
            if not match:
                findings.append(
                    Finding(
                        rule_id="HF-ILLUS-DUAL-PAIR",
                        severity=Severity.ERROR,
                        message=(
                            f"Dual-pair filename must match "
                            f"<stem>_concept.(jpg|jpeg|png) or <stem>_computed.(png|jpg|jpeg): "
                            f"{path.name}"
                        ),
                        path=str(path),
                    )
                )
            else:
                key = (path.parent.resolve(), match.group("stem"))
                role = match.group("role").lower()
                pair_groups.setdefault(key, {}).setdefault(role, []).append(path)

        verified.append(info)

    if dual_pair:
        for (parent, stem), roles in sorted(pair_groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
            has_concept = bool(roles.get("concept"))
            has_computed = bool(roles.get("computed"))
            if not (has_concept and has_computed):
                missing = "computed" if has_concept else "concept"
                findings.append(
                    Finding(
                        rule_id="HF-ILLUS-DUAL-PAIR",
                        severity=Severity.ERROR,
                        message=f"Missing '{missing}' counterpart for dual-pair stem '{stem}'",
                        path=str(parent / stem),
                    )
                )
            for role_name, role_paths in roles.items():
                if len(role_paths) > 1:
                    findings.append(
                        Finding(
                            rule_id="HF-ILLUS-DUAL-DUP",
                            severity=Severity.ERROR,
                            message=(
                                f"Multiple '{role_name}' files found for dual-pair stem '{stem}'"
                            ),
                            path=str(parent / stem),
                        )
                    )

    ok = not any(f.severity == Severity.ERROR for f in findings)
    return (
        ExitCode.OK if ok else ExitCode.FAIL,
        AuditReport(
            tool="illustrate-verify",
            ok=ok,
            findings=findings,
            metrics={
                "checked": len(paths),
                "valid_headers": len(verified),
                "images": verified,
                "dual_pairs": len(pair_groups),
            },
        ),
    )


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "illustrate",
        help="Safely render SVGs to PNG and verify raster image headers.",
    )
    nested = parser.add_subparsers(dest="illustrate_command", required=True)

    p_svg = nested.add_parser(
        "svg2png",
        help="Sanitize an SVG and render it to PNG via rsvg-convert.",
    )
    p_svg.add_argument("input", help="Input SVG file path.")
    p_svg.add_argument("-o", "--output", required=True, help="Output PNG file path.")
    p_svg.add_argument(
        "-w",
        "--width",
        type=int,
        default=1600,
        help="Target output width in pixels (default: 1600).",
    )
    p_svg.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )

    p_verify = nested.add_parser(
        "verify",
        help="Verify PNG/JPEG headers, dimensions, size, and optional dual-pair naming.",
    )
    p_verify.add_argument("paths", nargs="+", help="Image file paths to verify.")
    p_verify.add_argument(
        "--dual-pair",
        action="store_true",
        help="Verify <stem>_concept.(jpg|jpeg|png) + <stem>_computed.(png|jpg|jpeg) pairing.",
    )
    p_verify.add_argument(
        "--min-width",
        type=int,
        default=0,
        help="Require image width >= N pixels.",
    )
    p_verify.add_argument(
        "--max-bytes",
        type=int,
        default=0,
        help="Require image file size <= N bytes.",
    )
    p_verify.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def _emit(report: AuditReport, *, as_json: bool, quiet: bool) -> None:
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
        return
    if quiet and report.ok:
        return
    for finding in report.findings:
        stream = sys.stderr if finding.severity == Severity.ERROR else sys.stdout
        loc = f" ({finding.path})" if finding.path else ""
        stream.write(
            f"[{finding.severity.value.upper()}] {finding.rule_id}{loc}: {finding.message}\n"
        )
    if report.ok and not quiet:
        if report.tool == "illustrate-svg2png":
            m = report.metrics
            print(f"OK {m['output']} ({m['width']}x{m['height']}, {m['bytes']}B)")
        else:
            m = report.metrics
            print(f"OK verified {m['valid_headers']}/{m['checked']} image(s)")


def run(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    sub = getattr(args, "illustrate_command", None)
    if sub == "svg2png":
        code, report = render_svg_to_png(Path(args.input), Path(args.output), width=args.width)
        _emit(report, as_json=as_json, quiet=quiet)
        return int(code)
    if sub == "verify":
        code, report = verify_images(
            [Path(p) for p in args.paths],
            dual_pair=bool(args.dual_pair),
            min_width=int(args.min_width),
            max_bytes=int(args.max_bytes),
        )
        _emit(report, as_json=as_json, quiet=quiet)
        return int(code)
    sys.stderr.write("hyperfocused illustrate: missing subcommand (svg2png or verify)\n")
    return int(ExitCode.USAGE)
