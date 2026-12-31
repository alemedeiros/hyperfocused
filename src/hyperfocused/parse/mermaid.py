"""Fail-closed Mermaid diagram resolver with strict SVG sanitization."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from hyperfocused.models import Finding, Severity
from hyperfocused.parse.ir import MermaidBlock
from hyperfocused.svgsafe import SvgSafetyError, sanitize_svg

_DIAGRAM_ID_RE = re.compile(
    r"^\s*%%\s*id\s*:\s*([A-Za-z0-9._-]+)\s*$", re.MULTILINE | re.IGNORECASE
)
_SECURITY_LEVEL_RE = re.compile(r"securityLevel", re.IGNORECASE)
_DIRECTIVE_UNSAFE_RE = re.compile(
    r"%%\{(?:(?!\}%%)[\s\S])*?\b(?:loose|antiscript)\b", re.IGNORECASE
)

_STRICT_MMDC_CONFIG = {
    "securityLevel": "strict",
    "htmlLabels": False,
    "maxTextSize": 50000,
}


class MermaidResolutionError(RuntimeError):
    """Raised when a Mermaid block cannot be resolved safely (fail-closed)."""

    def __init__(self, message: str, *, finding: Finding) -> None:
        super().__init__(message)
        self.finding = finding


def extract_mermaid_id(diagram_text: str) -> str:
    """Extract optional `%% id: <key>` identifier from Mermaid source."""
    match = _DIAGRAM_ID_RE.search(diagram_text)
    return match.group(1).strip() if match else ""


def _validate_mapped_svg_path(mapped_value: str, project_root: Path) -> Path:
    if not mapped_value or "\x00" in mapped_value:
        raise ValueError("Empty or invalid mapped Mermaid SVG path")
    rel = Path(mapped_value)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"Mapped Mermaid SVG path must be relative within project root: {mapped_value!r}")

    root_resolved = project_root.resolve()
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError as exc:
            raise ValueError(f"Mapped Mermaid SVG path does not exist: {mapped_value!r}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"Mapped Mermaid SVG path must not contain symlinks: {mapped_value!r}")

    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Mapped Mermaid SVG path is not a regular file: {mapped_value!r}")

    resolved = cur.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Mapped Mermaid SVG path escapes project root: {mapped_value!r}")

    return resolved


def _check_mermaid_directive_safety(diagram_text: str) -> str | None:
    if _SECURITY_LEVEL_RE.search(diagram_text):
        return "Mermaid block contains forbidden 'securityLevel' directive"
    if _DIRECTIVE_UNSAFE_RE.search(diagram_text):
        return "Mermaid block contains forbidden 'loose' or 'antiscript' directive"
    return None


def _fail(
    message: str,
    *,
    path_str: str,
    line: int,
    diagram_id: str,
) -> MermaidResolutionError:
    finding = Finding(
        rule_id="HF-MERMAID-UNRESOLVED",
        severity=Severity.ERROR,
        message=message,
        path=path_str,
        line=line,
        context=diagram_id,
    )
    return MermaidResolutionError(message, finding=finding)


def resolve_mermaid(
    diagram_text: str,
    *,
    mermaid_map: dict[str, str] | None = None,
    project_root: Path | None = None,
    allow_raw: bool = False,
    line: int = 0,
    source_path: Path | None = None,
) -> tuple[MermaidBlock, list[Finding]]:
    """Resolve a Mermaid diagram block safely without index-based sidecars.

    Resolution order:
    1. Explicit `%% id: <key>` lookup in `mermaid_map` (non-symlink inside `project_root`), sanitized via `svgsafe`.
    2. Local `mmdc` binary on `PATH` with strict config and directive rejection, sanitized via `svgsafe`.
    3. Raw passthrough (`svg_bytes=b""` + `HF-MERMAID-RAW` warning) only when `allow_raw=True`.
    4. Fail closed by raising `MermaidResolutionError` (`HF-MERMAID-UNRESOLVED`).
    """
    path_str = str(source_path) if source_path is not None else ""
    diagram_id = extract_mermaid_id(diagram_text)

    # 1. Explicit ID map lookup
    if diagram_id and mermaid_map is not None and diagram_id in mermaid_map:
        if project_root is None:
            raise _fail(
                f"Cannot resolve mapped Mermaid diagram '{diagram_id}' without project_root",
                path_str=path_str,
                line=line,
                diagram_id=diagram_id,
            )
        try:
            svg_path = _validate_mapped_svg_path(mermaid_map[diagram_id], Path(project_root))
            raw_bytes = svg_path.read_bytes()
            safe_bytes = sanitize_svg(raw_bytes)
        except (OSError, ValueError, SvgSafetyError) as exc:
            raise _fail(
                f"Unsafe or invalid mapped Mermaid SVG for '{diagram_id}': {exc}",
                path_str=path_str,
                line=line,
                diagram_id=diagram_id,
            ) from exc
        return MermaidBlock(
            diagram_id=diagram_id,
            raw=diagram_text,
            svg_bytes=safe_bytes,
            line=line,
        ), []

    # 2. Local mmdc binary with strict sandbox config
    mmdc_bin = shutil.which("mmdc")
    if mmdc_bin is not None:
        unsafe_reason = _check_mermaid_directive_safety(diagram_text)
        if unsafe_reason is not None:
            raise _fail(
                unsafe_reason,
                path_str=path_str,
                line=line,
                diagram_id=diagram_id,
            )
        with tempfile.TemporaryDirectory(prefix="hf-mmdc-") as tmpdir:
            tmp = Path(tmpdir)
            cfg_path = tmp / "strict_cfg.json"
            in_path = tmp / "input.mmd"
            out_path = tmp / "output.svg"
            cfg_path.write_text(json.dumps(_STRICT_MMDC_CONFIG), encoding="utf-8")
            in_path.write_text(diagram_text, encoding="utf-8")
            try:
                proc = subprocess.run(
                    [mmdc_bin, "-c", str(cfg_path), "-i", str(in_path), "-o", str(out_path)],
                    shell=False,
                    timeout=30,
                    capture_output=True,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise _fail(
                    f"mmdc invocation failed for Mermaid diagram '{diagram_id or '<anon>'}': {exc}",
                    path_str=path_str,
                    line=line,
                    diagram_id=diagram_id,
                ) from exc
            if proc.returncode != 0 or not out_path.is_file():
                stderr_tail = proc.stderr.decode("utf-8", errors="replace").strip()[:300]
                raise _fail(
                    f"mmdc exited with code {proc.returncode}: {stderr_tail}",
                    path_str=path_str,
                    line=line,
                    diagram_id=diagram_id,
                )
            try:
                safe_bytes = sanitize_svg(out_path.read_bytes())
            except (OSError, SvgSafetyError) as exc:
                raise _fail(
                    f"mmdc produced unsafe SVG for '{diagram_id or '<anon>'}': {exc}",
                    path_str=path_str,
                    line=line,
                    diagram_id=diagram_id,
                ) from exc
        return MermaidBlock(
            diagram_id=diagram_id,
            raw=diagram_text,
            svg_bytes=safe_bytes,
            line=line,
        ), []

    # 3. Explicit raw fallback
    if allow_raw:
        warning = Finding(
            rule_id="HF-MERMAID-RAW",
            severity=Severity.WARNING,
            message=(
                f"Mermaid diagram '{diagram_id or '<anon>'}' passed through raw (no mapped SVG or mmdc)"
            ),
            path=path_str,
            line=line,
            context=diagram_id,
        )
        return MermaidBlock(
            diagram_id=diagram_id,
            raw=diagram_text,
            svg_bytes=b"",
            line=line,
        ), [warning]

    # 4. Fail closed
    raise _fail(
        f"Unresolved Mermaid diagram '{diagram_id or '<anon>'}' (no mapped SVG and mmdc not on PATH)",
        path_str=path_str,
        line=line,
        diagram_id=diagram_id,
    )
