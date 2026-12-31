"""Clean-copy portable Git publisher for hyperfocused projects."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote

from hyperfocused.models import AuditReport, ExitCode, Finding, Severity
from hyperfocused.qa.pii import ADVISORY_PII_RULES, scan_pii

STRIP_EXTENSIONS = frozenset({".gdoc", ".gsheet", ".gslides", ".gform", ".gdrive", ".gsite"})
STRIP_DIRS = frozenset({"metadata", ".git", "_markdown_source"})

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[\\/]")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_REF_DEF_RE = re.compile(r"^\s*\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))")
_HTML_ATTR_RE = re.compile(
    r"\b(?:src|href)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
    re.IGNORECASE,
)
_SKIP_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def validate_destination(dest: Path, *, forbid_equal_to: Path | None = None) -> str | None:
    """Validate that a publish destination is safe (not /, $HOME, .git, or root)."""
    raw = str(dest)
    if "\x00" in raw:
        return "Destination path must not contain NUL bytes"
    resolved = dest.expanduser().resolve()
    fs_root = Path(os.path.sep).resolve()
    home_dir = Path.home().resolve()
    if resolved == fs_root:
        return f"Refusing filesystem root as destination: {resolved}"
    if resolved == home_dir:
        return f"Refusing home directory as destination: {resolved}"
    if ".git" in resolved.parts:
        return f"Refusing destination inside .git/: {resolved}"
    if forbid_equal_to is not None and resolved == forbid_equal_to.resolve():
        return f"Refusing destination equal to project root: {resolved}"
    return None


def find_symlinks(root: Path, *, skip_dir_contents: frozenset[str] = frozenset({".git"})) -> list[Path]:
    """Walk `root` with os.lstat (followlinks=False) and return every symlink path found."""
    symlinks: list[Path] = []
    try:
        root_st = os.lstat(root)
    except OSError:
        return symlinks
    if stat.S_ISLNK(root_st.st_mode):
        return [root]

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            try:
                st = os.lstat(child)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                symlinks.append(child)
                continue
            if name in skip_dir_contents:
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            child = current / name
            try:
                st = os.lstat(child)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                symlinks.append(child)
    return symlinks


def _iter_inline_links(line: str) -> list[str]:
    """Extract inline Markdown link/image destinations including nested brackets."""
    found: list[str] = []
    n = len(line)
    idx = 0
    while idx < n:
        if line[idx] == "\\":
            idx += 2
            continue
        if line[idx] == "[":
            depth = 1
            j = idx + 1
            while j < n and depth > 0:
                ch = line[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                j += 1
            if depth == 0 and j < n and line[j] == "(":
                k = j + 1
                while k < n and line[k].isspace():
                    k += 1
                target = ""
                if k < n and line[k] == "<":
                    end_angle = line.find(">", k + 1)
                    if end_angle != -1:
                        target = line[k + 1 : end_angle]
                        after = end_angle + 1
                    else:
                        after = n
                else:
                    start = k
                    p_depth = 0
                    while k < n:
                        ch = line[k]
                        if ch == "\\":
                            k += 2
                            continue
                        if ch == "(":
                            p_depth += 1
                        elif ch == ")":
                            if p_depth == 0:
                                break
                            p_depth -= 1
                        elif ch.isspace() and p_depth == 0:
                            break
                        k += 1
                    target = line[start:k]
                    after = k
                if after <= n:
                    # Verify closing ')' exists after optional title
                    p_check = after
                    valid_close = False
                    while p_check < n:
                        if line[p_check] == "\\":
                            p_check += 2
                            continue
                        if line[p_check] == ")":
                            valid_close = True
                            break
                        p_check += 1
                    if valid_close and target:
                        found.append(target)
        idx += 1
    return found


def _extract_markdown_targets(text: str) -> list[tuple[int, str]]:
    """Extract link/image targets from inline Markdown, reference defs, and HTML src/href."""
    targets: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for lineno, line in enumerate(text.splitlines(), start=1):
        fence_m = _FENCE_RE.match(line)
        if fence_m:
            marker = fence_m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            continue
        if in_fence:
            continue

        cleaned_line = _INLINE_CODE_RE.sub("", line)

        ref_m = _REF_DEF_RE.match(cleaned_line)
        if ref_m:
            target = ref_m.group(1) if ref_m.group(1) is not None else ref_m.group(2)
            targets.append((lineno, target))

        for target in _iter_inline_links(cleaned_line):
            targets.append((lineno, target))

        for m in _HTML_ATTR_RE.finditer(cleaned_line):
            target = m.group(1) if m.group(1) is not None else (
                m.group(2) if m.group(2) is not None else m.group(3)
            )
            targets.append((lineno, target))

    return targets


def check_markdown_links(
    md_path: Path,
    text: str,
    *,
    effective_base_dir: Path,
    containment_root: Path,
) -> list[Finding]:
    """Verify relative links/images resolve strictly inside containment_root."""
    findings: list[Finding] = []
    root_resolved = containment_root.resolve()
    base_resolved = effective_base_dir.resolve()

    for lineno, raw_target in _extract_markdown_targets(text):
        if _CONTROL_RE.search(raw_target):
            findings.append(
                Finding(
                    rule_id="HF-LINK-CONTROL",
                    severity=Severity.ERROR,
                    message=f"Link target contains NUL or control character: {raw_target!r}",
                    path=str(md_path),
                    line=lineno,
                )
            )
            continue

        decoded = unquote(raw_target)
        if _CONTROL_RE.search(decoded):
            findings.append(
                Finding(
                    rule_id="HF-LINK-CONTROL",
                    severity=Severity.ERROR,
                    message=f"Decoded link target contains NUL or control character: {raw_target!r}",
                    path=str(md_path),
                    line=lineno,
                )
            )
            continue

        stripped = decoded.strip()
        lower = stripped.lower()
        if not stripped or stripped.startswith("#"):
            continue
        if lower.startswith("file:"):
            findings.append(
                Finding(
                    rule_id="HF-LINK-FILE-URI",
                    severity=Severity.ERROR,
                    message=f"Forbidden file:// link target: {raw_target!r}",
                    path=str(md_path),
                    line=lineno,
                )
            )
            continue
        if lower.startswith(_SKIP_SCHEMES):
            continue

        no_frag = stripped.split("#", 1)[0].split("?", 1)[0]
        if not no_frag:
            continue
        if no_frag.startswith("/") or _DRIVE_PREFIX_RE.match(no_frag):
            findings.append(
                Finding(
                    rule_id="HF-LINK-ESCAPE",
                    severity=Severity.ERROR,
                    message=f"Absolute link escapes containment root: {raw_target!r}",
                    path=str(md_path),
                    line=lineno,
                )
            )
            continue

        resolved_target = (base_resolved / no_frag).resolve()
        if not resolved_target.is_relative_to(root_resolved):
            findings.append(
                Finding(
                    rule_id="HF-LINK-ESCAPE",
                    severity=Severity.ERROR,
                    message=f"Relative link escapes containment root: {raw_target!r}",
                    path=str(md_path),
                    line=lineno,
                )
            )

    return findings


def scan_markdown_file(
    md_path: Path,
    *,
    effective_base_dir: Path,
    containment_root: Path,
    extra_pii_patterns: Sequence[re.Pattern[str]] = (),
) -> list[Finding]:
    """Run PII scan and relative-link containment checks on a single Markdown file."""
    findings: list[Finding] = []
    try:
        text = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        findings.append(
            Finding(
                rule_id="HF-MD-READ",
                severity=Severity.ERROR,
                message=f"Failed to read Markdown file: {exc}",
                path=str(md_path),
            )
        )
        return findings

    for match in scan_pii(text, extra_patterns=extra_pii_patterns):
        findings.append(
            Finding(
                rule_id=match.rule_id,
                severity=(
                    Severity.WARNING if match.rule_id in ADVISORY_PII_RULES else Severity.ERROR
                ),
                message=f"PII/secret match ({match.kind}): {match.match_text!r}",
                path=str(md_path),
                line=match.line,
                col=match.col,
            )
        )

    findings.extend(
        check_markdown_links(
            md_path,
            text,
            effective_base_dir=effective_base_dir,
            containment_root=containment_root,
        )
    )
    return findings


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def export_git(
    source_root: Path,
    dest_dir: Path,
    *,
    include_pdfs: bool = False,
    dry_run: bool = False,
    verify_only: bool = False,
    extra_pii_patterns: Sequence[re.Pattern[str]] = (),
    strip_extensions: frozenset[str] = STRIP_EXTENSIONS,
    strip_dirs: frozenset[str] = STRIP_DIRS,
) -> tuple[ExitCode, AuditReport]:
    """Export portable Markdown and assets into a clean target dir with SHA-256 checks."""
    findings: list[Finding] = []
    src_raw = source_root.expanduser()
    dst_raw = dest_dir.expanduser()

    try:
        src_raw_st = os.lstat(src_raw)
    except OSError:
        src_raw_st = None
    if src_raw_st is not None and stat.S_ISLNK(src_raw_st.st_mode):
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-SYMLINK",
                severity=Severity.ERROR,
                message="Refusing symlinked export source root",
                path=str(src_raw),
            )
        )
        return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)

    if os.path.lexists(dst_raw):
        dst_raw_st = os.lstat(dst_raw)
        if stat.S_ISLNK(dst_raw_st.st_mode):
            findings.append(
                Finding(
                    rule_id="HF-PUBLISH-SYMLINK",
                    severity=Severity.ERROR,
                    message="Refusing symlinked export destination root",
                    path=str(dst_raw),
                )
            )
            return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)

    src_root = src_raw.resolve()

    dest_err = validate_destination(dst_raw, forbid_equal_to=src_root)
    if dest_err is not None:
        findings.append(
            Finding(
                rule_id="HF-GIT-DEST",
                severity=Severity.ERROR,
                message=dest_err,
                path=str(dst_raw),
            )
        )
        return ExitCode.USAGE, AuditReport(tool="publish-git", ok=False, findings=findings)

    dst_root = dst_raw.resolve()
    if os.path.lexists(dst_root) and dst_root.is_dir():
        dst_symlinks = find_symlinks(dst_root)
        if dst_symlinks:
            for link in dst_symlinks:
                findings.append(
                    Finding(
                        rule_id="HF-PUBLISH-SYMLINK",
                        severity=Severity.ERROR,
                        message="Symlinks are forbidden in export destination tree",
                        path=str(link),
                    )
                )
            return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)
    if not src_root.is_dir():
        findings.append(
            Finding(
                rule_id="HF-GIT-SOURCE",
                severity=Severity.ERROR,
                message=f"Source root does not exist or is not a directory: {src_root}",
                path=str(src_root),
            )
        )
        return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)

    symlinks = find_symlinks(src_root)
    if symlinks:
        for link in symlinks:
            findings.append(
                Finding(
                    rule_id="HF-PUBLISH-SYMLINK",
                    severity=Severity.ERROR,
                    message="Symlinks are forbidden in publish source tree",
                    path=str(link),
                )
            )
        return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)

    planned: list[tuple[Path, Path]] = []
    skipped_files = 0
    for dirpath, dirnames, filenames in os.walk(src_root, topdown=True, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            if name in strip_dirs:
                continue
            if child.resolve() == dst_root:
                continue
            kept.append(name)
        dirnames[:] = kept

        for name in sorted(filenames):
            src_file = current / name
            ext = src_file.suffix.lower()
            if ext in strip_extensions:
                skipped_files += 1
                continue
            if ext == ".pdf" and not include_pdfs:
                skipped_files += 1
                continue
            st = os.lstat(src_file)
            if not stat.S_ISREG(st.st_mode):
                findings.append(
                    Finding(
                        rule_id="HF-GIT-NONREG",
                        severity=Severity.ERROR,
                        message="Refusing non-regular file in export tree",
                        path=str(src_file),
                    )
                )
                return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)
            rel = src_file.relative_to(src_root)
            planned.append((src_file, dst_root / rel))

    # Pre-scan Markdown files before copying so leaks/escapes never hit dest_dir
    for src_file, _ in planned:
        if src_file.suffix.lower() == ".md":
            rel = src_file.relative_to(src_root)
            findings.extend(
                scan_markdown_file(
                    src_file,
                    effective_base_dir=(dst_root / rel).parent,
                    containment_root=dst_root,
                    extra_pii_patterns=extra_pii_patterns,
                )
            )

    if dry_run or verify_only:
        ok = not any(f.severity == Severity.ERROR for f in findings)
        return (
            ExitCode.OK if ok else ExitCode.FAIL,
            AuditReport(
                tool="publish-git",
                ok=ok,
                findings=findings,
                metrics={
                    "target": "git",
                    "mode": "dry-run" if dry_run else "verify-only",
                    "source_root": str(src_root),
                    "dest_dir": str(dst_root),
                    "planned_files": len(planned),
                    "skipped_files": skipped_files,
                },
            ),
        )

    if any(f.severity == Severity.ERROR for f in findings):
        return (
            ExitCode.FAIL,
            AuditReport(
                tool="publish-git",
                ok=False,
                findings=findings,
                metrics={
                    "target": "git",
                    "mode": "aborted",
                    "source_root": str(src_root),
                    "dest_dir": str(dst_root),
                    "copied_files": 0,
                    "skipped_files": skipped_files,
                },
            ),
        )

    dst_root.mkdir(parents=True, exist_ok=True)
    copied: list[tuple[Path, Path, str]] = []
    for src_file, dst_file in planned:
        if not dst_file.parent.resolve().is_relative_to(dst_root):
            findings.append(
                Finding(
                    rule_id="HF-PUBLISH-SYMLINK",
                    severity=Severity.ERROR,
                    message=f"Export destination parent escapes destination root: {dst_file}",
                    path=str(dst_file),
                )
            )
            return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)
        if os.path.lexists(dst_file):
            dst_st = os.lstat(dst_file)
            if stat.S_ISLNK(dst_st.st_mode):
                findings.append(
                    Finding(
                        rule_id="HF-PUBLISH-SYMLINK",
                        severity=Severity.ERROR,
                        message=f"Refusing to overwrite symlink in export destination: {dst_file}",
                        path=str(dst_file),
                    )
                )
                return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dst_file)
        src_hash = _sha256_file(src_file)
        dst_hash = _sha256_file(dst_file)
        if src_hash != dst_hash:
            findings.append(
                Finding(
                    rule_id="HF-GIT-SHA256",
                    severity=Severity.ERROR,
                    message=f"SHA-256 mismatch after copy ({src_hash} != {dst_hash})",
                    path=str(dst_file),
                )
            )
            return ExitCode.FAIL, AuditReport(tool="publish-git", ok=False, findings=findings)
        copied.append((src_file, dst_file, dst_hash))

    ok = not any(f.severity == Severity.ERROR for f in findings)
    return (
        ExitCode.OK if ok else ExitCode.FAIL,
        AuditReport(
            tool="publish-git",
            ok=ok,
            findings=findings,
            metrics={
                "target": "git",
                "mode": "execute",
                "source_root": str(src_root),
                "dest_dir": str(dst_root),
                "copied_files": len(copied),
                "skipped_files": skipped_files,
                "sha256_verified": len(copied),
            },
        ),
    )
