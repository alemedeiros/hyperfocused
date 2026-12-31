"""`hyperfocused publish` subcommand: atomic local/drive mirror tuck and git export."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hyperfocused.manifest import (
    MANIFEST_FILENAME,
    ManifestError,
    _validate_single_component,
    find_manifest,
    load_manifest,
)
from hyperfocused.models import AuditReport, ExitCode, Finding, ProjectManifest, Severity
from hyperfocused.publish.git_export import (
    export_git,
    find_symlinks,
    scan_markdown_file,
    validate_destination,
)

PROTECTED_EXTS = frozenset({".gdoc", ".gsheet", ".gslides", ".gform", ".gdrive", ".gsite", ".pdf"})
PROTECTED_DIRS = frozenset({"metadata", ".git"})
DRIVE_STUB_EXTS = frozenset({".gdoc", ".gsheet"})

_DRIVE_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{15,80}\Z")
_DRIVE_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class MoveOp:
    src: Path
    dst: Path


def _is_protected_file(path: Path) -> bool:
    return path.suffix.lower() in PROTECTED_EXTS


def _dir_contains_protected(directory: Path) -> bool:
    """Recursively check whether `directory` contains any protected dir or file."""
    for dirpath, dirnames, filenames in os.walk(directory, topdown=True, followlinks=False):
        for name in dirnames:
            if name in PROTECTED_DIRS:
                return True
        for name in filenames:
            if Path(name).suffix.lower() in PROTECTED_EXTS:
                return True
    return False


def _collect_move_plan(
    root: Path,
    archive_root: Path,
    archive_name: str,
) -> list[MoveOp]:
    """Build deterministic MoveOp list preserving protected items recursively."""
    ops: list[MoveOp] = []
    seen_pairs: set[tuple[Path, Path]] = set()

    def _add(src: Path, dst: Path) -> None:
        key = (src, dst)
        if key not in seen_pairs:
            seen_pairs.add(key)
            ops.append(MoveOp(src=src, dst=dst))

    def _walk_src(current: Path) -> None:
        is_root = current == root
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            name = entry.name
            src_path = current / name
            rel = src_path.relative_to(root)
            dst_path = archive_root / rel

            if is_root and name in {archive_name, MANIFEST_FILENAME}:
                continue
            if name in PROTECTED_DIRS:
                continue

            st = os.lstat(src_path)
            if stat.S_ISDIR(st.st_mode):
                if _dir_contains_protected(src_path):
                    _walk_src(src_path)
                else:
                    _add(src_path, dst_path)
            else:
                if _is_protected_file(src_path):
                    continue
                _add(src_path, dst_path)

    def _walk_archive(current: Path) -> None:
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            dst_path = current / entry.name
            rel = dst_path.relative_to(archive_root)
            src_path = root / rel
            st = os.lstat(dst_path)
            if stat.S_ISDIR(st.st_mode) and os.path.isdir(src_path):
                _walk_archive(dst_path)
            else:
                _add(src_path, dst_path)

    _walk_src(root)
    if archive_root.is_dir():
        _walk_archive(archive_root)

    ops.sort(key=lambda op: str(op.src))
    return ops


def _nearest_existing_parent(path: Path) -> Path:
    current = path.parent
    while not os.path.lexists(current):
        parent = current.parent
        if parent == current:
            break
        current = parent
    return current


def _collect_markdown_targets(
    root: Path,
    archive_root: Path,
    ops: list[MoveOp],
) -> list[tuple[Path, Path]]:
    """Return (actual_md_path, post_tuck_base_dir) pairs for PII and link checks."""
    results: list[tuple[Path, Path]] = []
    seen: set[Path] = set()

    for op in ops:
        if os.path.lexists(op.src):
            st = os.lstat(op.src)
            if stat.S_ISDIR(st.st_mode):
                for dirpath, _, filenames in os.walk(op.src, topdown=True, followlinks=False):
                    for name in sorted(filenames):
                        if name.lower().endswith(".md"):
                            actual = Path(dirpath) / name
                            if actual not in seen:
                                seen.add(actual)
                                rel = actual.relative_to(root)
                                results.append((actual, (archive_root / rel).parent))
            elif op.src.suffix.lower() == ".md" and op.src not in seen:
                seen.add(op.src)
                rel = op.src.relative_to(root)
                results.append((op.src, (archive_root / rel).parent))
        elif os.path.lexists(op.dst):
            st = os.lstat(op.dst)
            if stat.S_ISDIR(st.st_mode):
                for dirpath, _, filenames in os.walk(op.dst, topdown=True, followlinks=False):
                    for name in sorted(filenames):
                        if name.lower().endswith(".md"):
                            actual = Path(dirpath) / name
                            if actual not in seen:
                                seen.add(actual)
                                results.append((actual, actual.parent))
            elif op.dst.suffix.lower() == ".md" and op.dst not in seen:
                seen.add(op.dst)
                results.append((op.dst, op.dst.parent))

    return results


def verify_drive_stubs(
    root: Path,
    *,
    timeout: int = _DRIVE_TIMEOUT_SECONDS,
) -> tuple[list[Finding], dict[str, Any]]:
    """Validate .gdoc/.gsheet JSON stubs via optional Google Drive sync verifier adapter."""
    findings: list[Finding] = []
    valid_stubs: list[tuple[Path, str]] = []
    stub_count = 0

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        current = Path(dirpath)
        for name in sorted(filenames):
            stub_path = current / name
            if stub_path.suffix.lower() not in DRIVE_STUB_EXTS:
                continue
            stub_count += 1
            try:
                raw = stub_path.read_text(encoding="utf-8")
                data = json.loads(raw)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                findings.append(
                    Finding(
                        rule_id="HF-DRIVE-STUB-JSON",
                        severity=Severity.ERROR,
                        message=f"Invalid Drive stub JSON: {exc}",
                        path=str(stub_path),
                    )
                )
                continue

            if not isinstance(data, dict):
                findings.append(
                    Finding(
                        rule_id="HF-DRIVE-STUB-JSON",
                        severity=Severity.ERROR,
                        message="Drive stub JSON must be an object",
                        path=str(stub_path),
                    )
                )
                continue

            doc_id = data.get("doc_id")
            if not isinstance(doc_id, str) or not _DRIVE_ID_RE.fullmatch(doc_id):
                findings.append(
                    Finding(
                        rule_id="HF-DRIVE-STUB-ID",
                        severity=Severity.ERROR,
                        message=f"Invalid Drive stub doc_id: {doc_id!r}",
                        path=str(stub_path),
                    )
                )
                continue

            valid_stubs.append((stub_path, doc_id))

    verifier_name = os.environ.get("HYPERFOCUSED_DRIVE_VERIFIER", "").strip() or "gdrive"
    gdrive_bin = shutil.which(verifier_name)
    verified_count = 0
    skipped_offline = False

    if gdrive_bin is None:
        skipped_offline = True
        findings.append(
            Finding(
                rule_id="HF-DRIVE-NO-CLI",
                severity=Severity.WARNING,
                message=f"{verifier_name} binary not found; skipping remote stub verification",
                path=str(root),
            )
        )
        return findings, {
            "stubs_found": stub_count,
            "stubs_valid_id": len(valid_stubs),
            "stubs_verified": 0,
            "skipped_offline": True,
        }

    for stub_path, doc_id in valid_stubs:
        cmd = [gdrive_bin, "readonly", "info", "--json", "--", doc_id]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                shell=False,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            findings.append(
                Finding(
                    rule_id="HF-DRIVE-STUB-VERIFY",
                    severity=Severity.ERROR,
                    message=f"{verifier_name} info timed out after {timeout}s",
                    path=str(stub_path),
                )
            )
            continue
        except OSError as exc:
            findings.append(
                Finding(
                    rule_id="HF-DRIVE-STUB-VERIFY",
                    severity=Severity.ERROR,
                    message=f"Failed to execute {verifier_name}: {exc}",
                    path=str(stub_path),
                )
            )
            continue

        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            findings.append(
                Finding(
                    rule_id="HF-DRIVE-STUB-VERIFY",
                    severity=Severity.ERROR,
                    message=f"{verifier_name} info failed (exit {proc.returncode}): {detail}",
                    path=str(stub_path),
                )
            )
            continue
        verified_count += 1

    return findings, {
        "stubs_found": stub_count,
        "stubs_valid_id": len(valid_stubs),
        "stubs_verified": verified_count,
        "skipped_offline": skipped_offline,
    }


def _compile_extra_pii(manifest: ProjectManifest | None) -> list[re.Pattern[str]]:
    if manifest is None:
        return []
    raw_patterns = manifest.lint.get("extra_pii_patterns", [])
    return [re.compile(p) for p in raw_patterns]


def _ensure_dirs_tracked(directory: Path, created: list[Path]) -> None:
    """Create missing directories and record every newly created path in order."""
    missing: list[Path] = []
    current = directory
    while not os.path.lexists(current):
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for d in reversed(missing):
        d.mkdir(exist_ok=False)
        created.append(d)


def publish_local(
    root_dir: Path,
    *,
    target: str = "local",
    archive_dir: str = "_markdown_source",
    dry_run: bool = False,
    verify_only: bool = False,
    verify_stubs: bool = False,
    strict: bool = False,
    extra_pii_patterns: Sequence[re.Pattern[str]] = (),
    _rename_fn: Callable[[Path, Path], Any] | None = None,
) -> tuple[ExitCode, AuditReport]:
    """Perform two-phase atomic mirror tuck with reverse-order rollback journal."""
    findings: list[Finding] = []
    tool_name = f"publish-{target}"

    if target not in {"local", "drive"}:
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-TARGET",
                severity=Severity.ERROR,
                message=f"Unsupported mirror-tuck target: {target!r}",
            )
        )
        return ExitCode.USAGE, AuditReport(tool=tool_name, ok=False, findings=findings)

    try:
        archive_name = _validate_single_component(archive_dir, "--archive-dir")
    except ManifestError as exc:
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-ARCHIVE",
                severity=Severity.ERROR,
                message=str(exc),
                path=archive_dir,
            )
        )
        return ExitCode.USAGE, AuditReport(tool=tool_name, ok=False, findings=findings)

    if archive_name in PROTECTED_DIRS:
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-ARCHIVE",
                severity=Severity.ERROR,
                message=f"--archive-dir must not be a protected directory: {archive_name!r}",
                path=archive_name,
            )
        )
        return ExitCode.USAGE, AuditReport(tool=tool_name, ok=False, findings=findings)

    dest_err = validate_destination(root_dir)
    if dest_err is not None:
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-DEST",
                severity=Severity.ERROR,
                message=dest_err,
                path=str(root_dir),
            )
        )
        return ExitCode.USAGE, AuditReport(tool=tool_name, ok=False, findings=findings)

    raw_root = root_dir.expanduser()
    try:
        raw_root_st = os.lstat(raw_root)
    except OSError:
        raw_root_st = None
    if raw_root_st is not None and stat.S_ISLNK(raw_root_st.st_mode):
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-SYMLINK",
                severity=Severity.ERROR,
                message="Refusing symlinked publish root directory",
                path=str(raw_root),
            )
        )
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    root = raw_root.resolve()
    if not root.is_dir():
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-ROOT",
                severity=Severity.ERROR,
                message=f"Publish directory does not exist or is not a directory: {root}",
                path=str(root),
            )
        )
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    # Zero-symlink invariant
    symlinks = find_symlinks(root)
    if symlinks:
        for link in symlinks:
            findings.append(
                Finding(
                    rule_id="HF-PUBLISH-SYMLINK",
                    severity=Severity.ERROR,
                    message="Symlinks are forbidden in publish tree",
                    path=str(link),
                )
            )
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    archive_root = root / archive_name

    # Phase 1: build full MoveOp plan
    ops = _collect_move_plan(root, archive_root, archive_name)
    src_exists = [os.path.lexists(op.src) for op in ops]
    dst_exists = [os.path.lexists(op.dst) for op in ops]
    both_exist = [op for op, se, de in zip(ops, src_exists, dst_exists) if se and de]
    pending_ops = [op for op, se, de in zip(ops, src_exists, dst_exists) if se and not de]
    already_ops = [op for op, se, de in zip(ops, src_exists, dst_exists) if not se and de]

    if both_exist:
        for op in both_exist:
            findings.append(
                Finding(
                    rule_id="HF-PUBLISH-CONFLICT",
                    severity=Severity.ERROR,
                    message=f"Both source and archive destination exist: {op.src} -> {op.dst}",
                    path=str(op.src),
                )
            )
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    if pending_ops and already_ops:
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-PARTIAL",
                severity=Severity.ERROR,
                message=(
                    f"Partial mixed state detected: {len(pending_ops)} pending move(s) and "
                    f"{len(already_ops)} already-archived item(s); aborting with zero mutations"
                ),
                path=str(root),
            )
        )
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    is_idempotent_noop = bool(already_ops) and not pending_ops

    # Same-device check for pending moves
    if pending_ops:
        root_dev = os.lstat(root).st_dev
        for op in pending_ops:
            src_dev = os.lstat(op.src).st_dev
            dst_parent = _nearest_existing_parent(op.dst)
            dst_dev = os.lstat(dst_parent).st_dev if os.path.lexists(dst_parent) else root_dev
            if src_dev != dst_dev:
                findings.append(
                    Finding(
                        rule_id="HF-PUBLISH-XDEV",
                        severity=Severity.ERROR,
                        message=(
                            f"Cross-device rename refused: {op.src} (dev={src_dev}) -> "
                            f"{op.dst} (dev={dst_dev})"
                        ),
                        path=str(op.src),
                    )
                )
                return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings)

    # Pre-publish PII & link-containment check
    md_targets = _collect_markdown_targets(root, archive_root, ops)
    for md_path, eff_base_dir in md_targets:
        findings.extend(
            scan_markdown_file(
                md_path,
                effective_base_dir=eff_base_dir,
                containment_root=archive_root,
                extra_pii_patterns=extra_pii_patterns,
            )
        )

    # Optional Drive stub verification
    stub_metrics: dict[str, Any] = {}
    if target == "drive" and verify_stubs:
        stub_findings, stub_metrics = verify_drive_stubs(root)
        findings.extend(stub_findings)

    has_error = any(f.severity == Severity.ERROR for f in findings)
    has_warn = any(f.severity == Severity.WARNING for f in findings)
    failed = has_error or (strict and has_warn)

    metrics: dict[str, Any] = {
        "target": target,
        "root": str(root),
        "archive_dir": str(archive_root),
        "planned_moves": len(pending_ops),
        "already_archived": len(already_ops),
        "markdown_scanned": len(md_targets),
        "moves": [{"src": str(op.src), "dst": str(op.dst)} for op in pending_ops],
    }
    if stub_metrics:
        metrics["drive_stubs"] = stub_metrics

    if failed:
        metrics["status"] = "FAIL"
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings, metrics=metrics)

    if is_idempotent_noop or not pending_ops:
        metrics["status"] = "SKIP"
        metrics["mode"] = "dry-run" if dry_run else ("verify-only" if verify_only else "noop")
        return ExitCode.OK, AuditReport(tool=tool_name, ok=True, findings=findings, metrics=metrics)

    if dry_run:
        metrics["status"] = "DRY_RUN"
        metrics["mode"] = "dry-run"
        return ExitCode.OK, AuditReport(tool=tool_name, ok=True, findings=findings, metrics=metrics)

    if verify_only:
        metrics["status"] = "VERIFIED"
        metrics["mode"] = "verify-only"
        return ExitCode.OK, AuditReport(tool=tool_name, ok=True, findings=findings, metrics=metrics)

    # Phase 2: atomic os.rename with reverse-order rollback journal
    rename_impl = _rename_fn if _rename_fn is not None else os.rename
    created_dirs: list[Path] = []
    completed: list[MoveOp] = []
    try:
        for op in pending_ops:
            _ensure_dirs_tracked(op.dst.parent, created_dirs)
            rename_impl(op.src, op.dst)
            completed.append(op)
    except BaseException as exc:
        rollback_errors: list[str] = []
        for op in reversed(completed):
            try:
                os.rename(op.dst, op.src)
            except OSError as rb_exc:
                rollback_errors.append(f"{op.dst} -> {op.src}: {rb_exc}")
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        msg = f"Move failed ({exc}); rolled back {len(completed)} completed move(s)"
        if rollback_errors:
            msg += f"; rollback errors: {'; '.join(rollback_errors)}"
        findings.append(
            Finding(
                rule_id="HF-PUBLISH-ROLLBACK",
                severity=Severity.ERROR,
                message=msg,
                path=str(root),
            )
        )
        metrics["status"] = "ROLLED_BACK"
        metrics["rolled_back"] = len(completed)
        return ExitCode.FAIL, AuditReport(tool=tool_name, ok=False, findings=findings, metrics=metrics)

    metrics["status"] = "PUBLISHED"
    metrics["moved"] = len(completed)
    return ExitCode.OK, AuditReport(tool=tool_name, ok=True, findings=findings, metrics=metrics)


def _resolve_manifest(manifest_arg: str | None, start_hint: Path) -> ProjectManifest | None:
    if manifest_arg is not None:
        return load_manifest(Path(manifest_arg))
    found = find_manifest(start_hint)
    if found is not None:
        return load_manifest(found)
    return None


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "publish",
        help="Publish project output for local, drive, or clean git targets.",
    )
    parser.add_argument(
        "--target",
        choices=("local", "drive", "git"),
        default="local",
        help="Publish target mode (default: local; 'drive' enables optional Google Drive sync verifier adapter).",
    )
    parser.add_argument(
        "--dest",
        default=None,
        help="Target directory (required for --target git; optional root override for local/drive).",
    )
    parser.add_argument(
        "--archive-dir",
        default="_markdown_source",
        help="Single-component archive directory name for mirror tuck (default: _markdown_source).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run all pre-flight checks and print planned operations without mutating files.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Validate invariants and state without mutating files.",
    )
    parser.add_argument(
        "--verify-stubs",
        action="store_true",
        help=(
            "Verify .gdoc/.gsheet stubs via optional Google Drive sync verifier adapter "
            "(HYPERFOCUSED_DRIVE_VERIFIER, default: gdrive; only used when --target drive)."
        ),
    )
    parser.add_argument(
        "--include-pdfs",
        action="store_true",
        help="Include PDF files when exporting with --target git.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as errors.",
    )
    parser.add_argument(
        "--manifest",
        default=argparse.SUPPRESS,
        help="Path to hyperfocused.toml manifest.",
    )
    parser.add_argument(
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
        if finding.line:
            loc = f" ({finding.path}:{finding.line})"
        stream.write(
            f"[{finding.severity.value.upper()}] {finding.rule_id}{loc}: {finding.message}\n"
        )
    if report.ok and not quiet:
        status = report.metrics.get("status", "OK")
        if report.tool == "publish-git":
            mode = report.metrics.get("mode", "execute")
            count = report.metrics.get("copied_files", report.metrics.get("planned_files", 0))
            print(f"OK publish-git ({mode}): {count} file(s) -> {report.metrics.get('dest_dir', '')}")
        else:
            print(f"{status} {report.tool}: moved={report.metrics.get('moved', 0)} planned={report.metrics.get('planned_moves', 0)}")
            if status == "DRY_RUN":
                for mv in report.metrics.get("moves", []):
                    print(f"  PLAN {mv['src']} -> {mv['dst']}")


def run(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    target = str(args.target)
    manifest_arg = getattr(args, "manifest", None)
    dest_arg = args.dest
    start_hint = Path.cwd() if (target == "git" or not dest_arg) else Path(dest_arg)

    try:
        manifest = _resolve_manifest(manifest_arg, start_hint)
    except ManifestError as exc:
        report = AuditReport(
            tool=f"publish-{target}",
            ok=False,
            findings=[
                Finding(
                    rule_id="HF-MANIFEST",
                    severity=Severity.ERROR,
                    message=str(exc),
                    path=str(manifest_arg or start_hint),
                )
            ],
        )
        _emit(report, as_json=as_json, quiet=quiet)
        return int(ExitCode.FAIL)

    extra_pii = _compile_extra_pii(manifest)

    if target == "git":
        if not dest_arg:
            report = AuditReport(
                tool="publish-git",
                ok=False,
                findings=[
                    Finding(
                        rule_id="HF-GIT-DEST",
                        severity=Severity.ERROR,
                        message="--dest is required for --target git",
                    )
                ],
            )
            _emit(report, as_json=as_json, quiet=quiet)
            return int(ExitCode.USAGE)
        source_root = manifest.root_dir if manifest is not None else Path.cwd()
        code, report = export_git(
            source_root,
            Path(dest_arg),
            include_pdfs=bool(args.include_pdfs),
            dry_run=bool(args.dry_run),
            verify_only=bool(args.verify_only),
            extra_pii_patterns=extra_pii,
        )
        _emit(report, as_json=as_json, quiet=quiet)
        return int(code)

    if dest_arg is not None:
        dest_err = validate_destination(Path(dest_arg))
        if dest_err is not None:
            report = AuditReport(
                tool=f"publish-{target}",
                ok=False,
                findings=[
                    Finding(
                        rule_id="HF-PUBLISH-DEST",
                        severity=Severity.ERROR,
                        message=dest_err,
                        path=str(dest_arg),
                    )
                ],
            )
            _emit(report, as_json=as_json, quiet=quiet)
            return int(ExitCode.USAGE)
        root_dir = Path(dest_arg)
    else:
        root_dir = manifest.root_dir if manifest is not None else Path.cwd()

    code, report = publish_local(
        root_dir,
        target=target,
        archive_dir=str(args.archive_dir),
        dry_run=bool(args.dry_run),
        verify_only=bool(args.verify_only),
        verify_stubs=bool(args.verify_stubs),
        strict=bool(args.strict),
        extra_pii_patterns=extra_pii,
    )
    _emit(report, as_json=as_json, quiet=quiet)
    return int(code)
