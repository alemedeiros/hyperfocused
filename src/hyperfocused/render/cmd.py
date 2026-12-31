"""CLI subcommand handler for `hyperfocused render`."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hyperfocused.manifest import ManifestError, find_manifest, load_manifest
from hyperfocused.models import CalloutSpec, ExitCode, ProjectManifest, Severity
from hyperfocused.parse.ir import Booklet, Document
from hyperfocused.presets.schema import Preset, PresetError, load_alerts, load_preset
from hyperfocused.render.backend import (
    RenderBackend,
    RenderOptions,
    RenderResult,
    resolve_engine,
    validate_pdf_standard,
)
from hyperfocused.render.chrome import ChromeBackend

BackendFactory = Callable[[str], RenderBackend]

_HARD_DIAG_RULES = frozenset({"HF-MERMAID-UNRESOLVED", "HF-MATH-UNSUPPORTED"})
_DEFAULT_PRESET = "executive-brief"


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the `render` subcommand on the CLI parser."""
    p = subparsers.add_parser(
        "render",
        help="Render a Markdown file or project manifest to PDF.",
    )
    p.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Path to a .md file, hyperfocused.toml, or project directory.",
    )
    p.add_argument("--preset", default="", help="Preset slug to apply.")
    p.add_argument(
        "--engine",
        choices=["chrome", "typst"],
        default="",
        help="Render engine override (chrome or typst).",
    )
    p.add_argument(
        "--pdf-standard",
        dest="pdf_standard",
        default=None,
        help="PDF standard target (e.g. 'ua-1'; 'ua-2' is rejected).",
    )
    p.add_argument(
        "--page-size",
        dest="page_size",
        choices=["A4", "Letter"],
        default=None,
        help="Page size (A4 or Letter).",
    )
    p.add_argument(
        "--density",
        choices=["compact", "standard", "airy"],
        default=None,
        help="Typography density profile.",
    )
    p.add_argument(
        "--medium",
        choices=["screen", "print"],
        default=None,
        help="Output medium (screen or print).",
    )
    p.add_argument(
        "--large-print",
        dest="large_print",
        action="store_true",
        default=False,
        help="Enable large-print typography mode (requires standard density).",
    )
    p.add_argument(
        "--ink-mode",
        dest="ink_mode",
        choices=["rgb", "cmyk-k100"],
        default="rgb",
        help="Ink mode (rgb or cmyk-k100).",
    )
    p.add_argument(
        "--booklet",
        action="store_true",
        default=False,
        help="Render booklet output with cover and table of contents.",
    )
    p.add_argument("-o", "--out", default="", help="Output PDF path.")
    p.add_argument("--title", default="", help="Override document/booklet title.")
    p.add_argument("--subtitle", default="", help="Override document/booklet subtitle.")
    p.add_argument("--author", default="", help="Override author metadata.")
    p.add_argument("--lang", default="", help="Override BCP-47 language code.")
    p.add_argument(
        "--allow-raw-mermaid",
        dest="allow_raw_mermaid",
        action="store_true",
        default=False,
        help="Render unresolved Mermaid blocks as raw code instead of failing.",
    )
    p.add_argument(
        "--no-outlines",
        dest="no_outlines",
        action="store_true",
        default=False,
        help="Disable PDF document outline generation.",
    )
    p.add_argument(
        "--no-audit",
        dest="no_audit",
        action="store_true",
        default=False,
        help="Skip post-render PDF audit.",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        default=False,
        help="Treat warnings and audit issues as failures.",
    )
    p.add_argument(
        "--manifest",
        default=argparse.SUPPRESS,
        help="Path to hyperfocused.toml manifest.",
    )
    p.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def _emit_error(message: str, *, as_json: bool) -> None:
    if as_json:
        sys.stderr.write(json.dumps({"ok": False, "error": message}) + "\n")
    else:
        sys.stderr.write(f"hyperfocused render: {message}\n")


def _default_backend_factory(
    engine: str, *, alerts: Sequence[CalloutSpec] = ()
) -> RenderBackend:
    if engine == "chrome":
        return ChromeBackend(alerts=alerts)
    if engine == "typst":
        mod = importlib.import_module("hyperfocused.render.typst")
        backend_cls = mod.TypstBackend
        return backend_cls(alerts=alerts)
    raise ValueError(f"Unknown render engine: {engine!r}")


def _parse_markdown_file(
    md_path: Path,
    preset: Preset,
    *,
    manifest: ProjectManifest | None,
    allow_raw_mermaid: bool,
    custom_callouts: Sequence[CalloutSpec],
) -> Document:
    md_mod = importlib.import_module("hyperfocused.parse.markdown")
    build_document = md_mod.build_document
    text = md_path.read_text(encoding="utf-8")
    return build_document(
        text,
        source_path=md_path,
        preset=preset,
        mermaid_map=manifest.mermaid_map if manifest is not None else None,
        project_root=manifest.root_dir if manifest is not None else md_path.parent,
        allow_raw_mermaid=allow_raw_mermaid,
        custom_callouts=custom_callouts,
    )


def _check_hard_parse_errors(doc: Document) -> list[str]:
    errors: list[str] = []
    for finding in doc.diagnostics:
        if finding.severity == Severity.ERROR and finding.rule_id in _HARD_DIAG_RULES:
            loc = f"{finding.path}:{finding.line}" if finding.line else finding.path
            prefix = f"{loc}: " if loc else ""
            errors.append(f"{prefix}[{finding.rule_id}] {finding.message}")
    return errors


def _maybe_audit_pdf(pdf_path: Path, *, pdf_standard: str) -> dict[str, Any] | None:
    try:
        audit_mod = importlib.import_module("hyperfocused.qa.pdf_audit")
    except (ImportError, ModuleNotFoundError):
        return None
    audit_fn = getattr(audit_mod, "audit_pdf", None)
    if not callable(audit_fn):
        return None
    try:
        report = audit_fn(pdf_path, pdf_standard=pdf_standard)
    except TypeError:
        report = audit_fn(pdf_path)
    if hasattr(report, "to_dict"):
        return report.to_dict()
    if isinstance(report, dict):
        return report
    return None


def _resolve_manifest_if_present(
    manifest_arg: str | None, target_path: Path | None
) -> ProjectManifest | None:
    if manifest_arg:
        return load_manifest(Path(manifest_arg))
    if target_path is not None and target_path.is_file() and target_path.name == "hyperfocused.toml":
        return load_manifest(target_path)
    if target_path is not None and target_path.is_dir():
        found = find_manifest(target_path)
        if found is not None:
            return load_manifest(found)
    if target_path is None:
        found = find_manifest(Path.cwd())
        if found is not None:
            return load_manifest(found)
    return None


def _build_render_options(
    args: argparse.Namespace,
    preset: Preset,
    *,
    manifest: ProjectManifest | None,
    slot_medium: str = "",
    slot_density: str = "",
    slot_large_print: bool = False,
    project_root: Path | None = None,
    pdf_standard: str,
) -> RenderOptions:
    render_cfg = manifest.render if manifest is not None else {}
    medium = args.medium or slot_medium or str(render_cfg.get("medium", "screen"))
    density = args.density or slot_density or str(render_cfg.get("density", "standard"))
    large_print = bool(args.large_print or slot_large_print)
    page_size = args.page_size or str(render_cfg.get("page_size", preset.page.size)) or "A4"
    lang = args.lang or (manifest.lang if manifest is not None else "en") or "en"
    return RenderOptions(
        medium=medium,
        density=density,
        large_print=large_print,
        page_size=page_size,
        pdf_standard=pdf_standard,
        generate_outlines=not bool(args.no_outlines),
        ink_mode=str(args.ink_mode or "rgb"),
        allow_raw_mermaid=bool(args.allow_raw_mermaid),
        strict=bool(args.strict),
        project_root=project_root,
        title_override=str(args.title or ""),
        subtitle_override=str(args.subtitle or ""),
        author_override=str(args.author or (manifest.author if manifest is not None else "")),
        lang_override=lang,
    )


def _validate_density_large_print(density: str, large_print: bool) -> None:
    if large_print and density != "standard":
        raise ValueError(
            f"--large-print cannot be combined with --density {density!r} "
            "(must use 'standard' density)"
        )


def _output_dir_for_manifest(manifest: ProjectManifest) -> Path:
    raw = os.path.expandvars(os.path.expanduser(manifest.output_dir))
    p = Path(raw)
    if p.is_absolute():
        return p
    return (manifest.root_dir / p).resolve()


def _render_single_target(
    target: Document | Booklet,
    out_path: Path,
    preset: Preset,
    args: argparse.Namespace,
    *,
    manifest: ProjectManifest | None,
    slot_engine: str = "",
    slot_medium: str = "",
    slot_density: str = "",
    slot_large_print: bool = False,
    project_root: Path | None = None,
    alerts: Sequence[CalloutSpec] = (),
    backend_factory: BackendFactory | None = None,
) -> tuple[RenderResult, dict[str, Any] | None]:
    render_cfg = manifest.render if manifest is not None else {}
    manifest_engine = str(render_cfg.get("default_engine", "chrome"))
    engine = resolve_engine(
        preset,
        cli_engine=str(args.engine or ""),
        edition_engine=slot_engine,
        manifest_default=manifest_engine,
    )
    raw_pdf_std = (
        args.pdf_standard
        if args.pdf_standard is not None
        else str(preset.engine.pdf_standard or render_cfg.get("pdf_standard", "ua-1"))
    )
    pdf_std = validate_pdf_standard(raw_pdf_std, engine)
    if engine == "chrome" and args.pdf_standard is None:
        pdf_std = ""

    opts = _build_render_options(
        args,
        preset,
        manifest=manifest,
        slot_medium=slot_medium,
        slot_density=slot_density,
        slot_large_print=slot_large_print,
        project_root=project_root,
        pdf_standard=pdf_std,
    )
    _validate_density_large_print(opts.density, opts.large_print)

    backend = (
        backend_factory(engine)
        if backend_factory is not None
        else _default_backend_factory(engine, alerts=alerts)
    )
    avail, reason = backend.is_available()
    if not avail:
        raise FileNotFoundError(reason)

    result = backend.render(target, preset, out_path, opts)
    audit_dict = None
    if not args.no_audit:
        audit_dict = _maybe_audit_pdf(result.out_path, pdf_standard=pdf_std)
    return result, audit_dict


def _load_effective_preset(
    slug: str, manifest: ProjectManifest | None
) -> Preset:
    profiles_dir = (
        manifest.root_dir / manifest.profiles_dir if manifest is not None else None
    )
    if profiles_dir is not None and not profiles_dir.is_dir():
        profiles_dir = None
    return load_preset(slug, profiles_dir=profiles_dir)


def _collect_alerts(
    preset: Preset, manifest: ProjectManifest | None
) -> list[CalloutSpec]:
    alerts = list(preset.callouts) or list(load_alerts(preset))
    if manifest is not None and manifest.callouts:
        by_kind = {c.kind.upper(): c for c in alerts}
        for custom in manifest.callouts:
            by_kind[custom.kind.upper()] = custom
        alerts = list(by_kind.values())
    return alerts


def run(
    args: argparse.Namespace,
    *,
    backend_factory: BackendFactory | None = None,
) -> int:
    """Execute `hyperfocused render` and return an ExitCode int."""
    as_json = bool(getattr(args, "json", False))
    manifest_arg = getattr(args, "manifest", None)
    target_arg = getattr(args, "target", None)

    eff_density = args.density or "standard"
    try:
        _validate_density_large_print(eff_density, bool(args.large_print))
        if args.pdf_standard is not None and args.pdf_standard.strip().lower() == "ua-2":
            validate_pdf_standard(args.pdf_standard, args.engine or "chrome")
    except ValueError as exc:
        _emit_error(str(exc), as_json=as_json)
        return int(ExitCode.USAGE)

    target_path = Path(target_arg) if target_arg else None
    try:
        manifest = _resolve_manifest_if_present(manifest_arg, target_path)
    except ManifestError as exc:
        _emit_error(str(exc), as_json=as_json)
        return int(ExitCode.USAGE)

    is_standalone = (
        target_path is not None
        and target_path.suffix.lower() == ".md"
    )
    if not is_standalone and manifest is None:
        _emit_error(
            "No target .md file or hyperfocused.toml manifest found.",
            as_json=as_json,
        )
        return int(ExitCode.USAGE)

    results: list[dict[str, Any]] = []
    strict_failed = False

    try:
        if is_standalone:
            assert target_path is not None
            if not target_path.is_file():
                _emit_error(f"Input file not found: {target_path}", as_json=as_json)
                return int(ExitCode.USAGE)
            default_slug = (
                str(manifest.render.get("default_preset", _DEFAULT_PRESET))
                if manifest is not None
                else _DEFAULT_PRESET
            )
            preset_slug = str(args.preset or default_slug)
            preset = _load_effective_preset(preset_slug, manifest)
            alerts = _collect_alerts(preset, manifest)
            doc = _parse_markdown_file(
                target_path,
                preset,
                manifest=manifest,
                allow_raw_mermaid=bool(args.allow_raw_mermaid),
                custom_callouts=alerts,
            )
            hard_errors = _check_hard_parse_errors(doc)
            if hard_errors:
                _emit_error("; ".join(hard_errors), as_json=as_json)
                return int(ExitCode.FAIL)

            render_target: Document | Booklet = doc
            if args.booklet:
                render_target = Booklet(
                    title=str(args.title or doc.title or target_path.stem),
                    subtitle=str(args.subtitle or ""),
                    meta=dict(doc.meta),
                    intro_note="",
                    chapters=(doc,),
                )
            out_path = Path(args.out) if args.out else target_path.with_suffix(".pdf")
            project_root = manifest.root_dir if manifest is not None else target_path.parent
            res, audit = _render_single_target(
                render_target,
                out_path,
                preset,
                args,
                manifest=manifest,
                project_root=project_root,
                alerts=alerts,
                backend_factory=backend_factory,
            )
            if args.strict and (res.warnings or (audit is not None and not audit.get("ok", True))):
                strict_failed = True
            results.append(
                {
                    "out_path": str(res.out_path),
                    "engine": res.engine,
                    "pages": res.pages,
                    "pdf_standard": res.pdf_standard,
                    "warnings": list(res.warnings),
                    "audit": audit,
                }
            )
        else:
            assert manifest is not None
            out_dir = _output_dir_for_manifest(manifest)
            default_slug = str(manifest.render.get("default_preset", _DEFAULT_PRESET))

            for slot in manifest.documents:
                src_path = manifest.root_dir / slot.path
                if not src_path.is_file():
                    _emit_error(f"Input file not found: {src_path}", as_json=as_json)
                    return int(ExitCode.USAGE)
                preset_slug = str(args.preset or slot.preset or default_slug)
                preset = _load_effective_preset(preset_slug, manifest)
                alerts = _collect_alerts(preset, manifest)
                doc = _parse_markdown_file(
                    src_path,
                    preset,
                    manifest=manifest,
                    allow_raw_mermaid=bool(args.allow_raw_mermaid),
                    custom_callouts=alerts,
                )
                hard_errors = _check_hard_parse_errors(doc)
                if hard_errors:
                    _emit_error("; ".join(hard_errors), as_json=as_json)
                    return int(ExitCode.FAIL)

                out_path = out_dir / f"{src_path.stem}.pdf"
                res, audit = _render_single_target(
                    doc,
                    out_path,
                    preset,
                    args,
                    manifest=manifest,
                    slot_engine=slot.engine,
                    slot_medium=slot.medium,
                    slot_density=slot.density,
                    slot_large_print=slot.large_print,
                    project_root=manifest.root_dir,
                    alerts=alerts,
                    backend_factory=backend_factory,
                )
                if args.strict and (res.warnings or (audit is not None and not audit.get("ok", True))):
                    strict_failed = True
                results.append(
                    {
                        "out_path": str(res.out_path),
                        "engine": res.engine,
                        "pages": res.pages,
                        "pdf_standard": res.pdf_standard,
                        "warnings": list(res.warnings),
                        "audit": audit,
                    }
                )

            for edition in manifest.curiosities:
                edition_dir = manifest.root_dir / edition.source_dir
                preset_slug = str(args.preset or edition.preset or default_slug)
                preset = _load_effective_preset(preset_slug, manifest)
                alerts = _collect_alerts(preset, manifest)
                ch_files = (
                    [edition_dir / ch for ch in edition.chapters]
                    if edition.chapters
                    else sorted(edition_dir.glob("*.md"))
                )
                docs: list[Document] = []
                for ch_path in ch_files:
                    if not ch_path.is_file():
                        _emit_error(f"Input file not found: {ch_path}", as_json=as_json)
                        return int(ExitCode.USAGE)
                    doc = _parse_markdown_file(
                        ch_path,
                        preset,
                        manifest=manifest,
                        allow_raw_mermaid=bool(args.allow_raw_mermaid),
                        custom_callouts=alerts,
                    )
                    hard_errors = _check_hard_parse_errors(doc)
                    if hard_errors:
                        _emit_error("; ".join(hard_errors), as_json=as_json)
                        return int(ExitCode.FAIL)
                    docs.append(doc)
                    if edition.render_chapters:
                        ch_out = out_dir / edition.id / f"{ch_path.stem}.pdf"
                        res, audit = _render_single_target(
                            doc,
                            ch_out,
                            preset,
                            args,
                            manifest=manifest,
                            slot_engine=edition.engine,
                            slot_medium=edition.medium,
                            slot_density=edition.density,
                            slot_large_print=edition.large_print,
                            project_root=manifest.root_dir,
                            alerts=alerts,
                            backend_factory=backend_factory,
                        )
                        if args.strict and (
                            res.warnings or (audit is not None and not audit.get("ok", True))
                        ):
                            strict_failed = True
                        results.append(
                            {
                                "out_path": str(res.out_path),
                                "engine": res.engine,
                                "pages": res.pages,
                                "pdf_standard": res.pdf_standard,
                                "warnings": list(res.warnings),
                                "audit": audit,
                            }
                        )

                if edition.booklet_filename or args.booklet:
                    booklet_name = edition.booklet_filename or f"{edition.id}-booklet.pdf"
                    booklet = Booklet(
                        title=str(args.title or edition.title),
                        subtitle=str(args.subtitle or ""),
                        meta={"author": manifest.author} if manifest.author else {},
                        intro_note=edition.intro_note,
                        chapters=tuple(docs),
                    )
                    booklet_out = out_dir / edition.id / booklet_name
                    res, audit = _render_single_target(
                        booklet,
                        booklet_out,
                        preset,
                        args,
                        manifest=manifest,
                        slot_engine=edition.engine,
                        slot_medium=edition.medium,
                        slot_density=edition.density,
                        slot_large_print=edition.large_print,
                        project_root=manifest.root_dir,
                        alerts=alerts,
                        backend_factory=backend_factory,
                    )
                    if args.strict and (
                        res.warnings or (audit is not None and not audit.get("ok", True))
                    ):
                        strict_failed = True
                    results.append(
                        {
                            "out_path": str(res.out_path),
                            "engine": res.engine,
                            "pages": res.pages,
                            "pdf_standard": res.pdf_standard,
                            "warnings": list(res.warnings),
                            "audit": audit,
                        }
                    )
    except (ValueError, PresetError, ManifestError) as exc:
        _emit_error(str(exc), as_json=as_json)
        return int(ExitCode.USAGE)
    except (FileNotFoundError, ImportError, ModuleNotFoundError, NotImplementedError) as exc:
        _emit_error(str(exc), as_json=as_json)
        return int(ExitCode.MISSING_DEP)
    except (subprocess.TimeoutExpired, RuntimeError) as exc:
        if exc.__class__.__name__ == "MermaidResolutionError":
            _emit_error(str(exc), as_json=as_json)
            return int(ExitCode.FAIL)
        _emit_error(str(exc), as_json=as_json)
        return int(ExitCode.EXTERNAL_FAIL)
    except Exception as exc:
        if exc.__class__.__name__ == "MermaidResolutionError":
            _emit_error(str(exc), as_json=as_json)
            return int(ExitCode.FAIL)
        raise

    ok = not strict_failed
    if as_json:
        sys.stdout.write(json.dumps({"ok": ok, "outputs": results}) + "\n")
    else:
        for item in results:
            sys.stdout.write(
                f"rendered {item['out_path']} ({item['engine']}, {item['pages']} pages)\n"
            )
    return int(ExitCode.OK if ok else ExitCode.FAIL)
