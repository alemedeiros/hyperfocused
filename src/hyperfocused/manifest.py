"""TOML manifest discovery, validation, and loader."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from hyperfocused.models import CalloutSpec, DocumentSlot, EditionSpec, ProjectManifest

MANIFEST_FILENAME = "hyperfocused.toml"
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[\\/]")


class ManifestError(ValueError):
    """Raised when a hyperfocused.toml manifest is missing or invalid."""


def find_manifest(start: Path) -> Path | None:
    """Walk upward from `start` to locate `hyperfocused.toml`."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        candidate = directory / MANIFEST_FILENAME
        if candidate.is_file():
            return candidate
    return None


def _require_str(value: Any, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ManifestError(f"{field_name} must be a string")
    if "\x00" in value:
        raise ManifestError(f"{field_name} must not contain NUL bytes")
    if not allow_empty and not value.strip():
        raise ManifestError(f"{field_name} must not be empty")
    return value


def _validate_single_component(value: str, field_name: str) -> str:
    _require_str(value, field_name)
    if value in {".", ".."}:
        raise ManifestError(f"{field_name} must not be '.' or '..'")
    if "/" in value or "\\" in value:
        raise ManifestError(f"{field_name} must be a single path component: {value!r}")
    if Path(value).name != value:
        raise ManifestError(f"{field_name} must be a single path component: {value!r}")
    if value.strip() != value:
        raise ManifestError(f"{field_name} must not have leading or trailing whitespace")
    return value


def _validate_rel_inside_root(root_resolved: Path, raw_path: Any, field_name: str) -> str:
    rel = _require_str(raw_path, field_name)
    if Path(rel).is_absolute() or _DRIVE_PREFIX_RE.match(rel):
        raise ManifestError(f"{field_name} must be a relative path inside project root: {rel!r}")
    resolved = (root_resolved / rel).resolve()
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        raise ManifestError(f"{field_name} escapes project root: {rel!r}")
    return rel


def _validate_output_dir(root_resolved: Path, raw_path: Any) -> str:
    out = _require_str(raw_path, "output_dir")
    expanded = os.path.expandvars(os.path.expanduser(out))
    if "\x00" in expanded:
        raise ManifestError("output_dir must not contain NUL bytes")

    home_resolved = Path.home().resolve()
    root_fs = Path(os.path.sep).resolve()

    if Path(expanded).is_absolute() or _DRIVE_PREFIX_RE.match(expanded):
        resolved = Path(expanded).resolve()
        if resolved == root_fs:
            raise ManifestError(f"output_dir must not point to filesystem root: {out!r}")
        if resolved == home_resolved:
            raise ManifestError(f"output_dir must not point to home directory: {out!r}")
        if ".git" in resolved.parts:
            raise ManifestError(f"output_dir must not point inside .git: {out!r}")
        return out

    resolved = (root_resolved / out).resolve()
    if resolved == root_fs:
        raise ManifestError(f"output_dir must not point to filesystem root: {out!r}")
    if resolved == home_resolved:
        raise ManifestError(f"output_dir must not point to home directory: {out!r}")
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        raise ManifestError(f"output_dir must stay strictly inside project root: {out!r}")
    rel_parts = resolved.relative_to(root_resolved).parts
    if ".git" in rel_parts:
        raise ManifestError(f"output_dir must not point inside .git: {out!r}")
    return out


def _as_table(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ManifestError(f"[{name}] must be a TOML table")
    return value


def _parse_callout(entry: Any, idx: int) -> CalloutSpec:
    if not isinstance(entry, dict):
        raise ManifestError(f"callouts[{idx}] must be a table")
    return CalloutSpec(
        kind=_require_str(entry.get("kind", ""), f"callouts[{idx}].kind").upper(),
        label=_require_str(entry.get("label", ""), f"callouts[{idx}].label", allow_empty=True),
        fg=_require_str(entry.get("fg", "#111111"), f"callouts[{idx}].fg"),
        bg=_require_str(entry.get("bg", "#f5f5f5"), f"callouts[{idx}].bg"),
        border=_require_str(entry.get("border", "#666666"), f"callouts[{idx}].border"),
        icon=str(entry.get("icon", "info")),
        title_match=str(entry.get("title_match", "")),
        block_role=str(entry.get("block_role", "")),
        safety_triangle=bool(entry.get("safety_triangle", False)),
        sticky=bool(entry.get("sticky", False)),
        border_width_pt=float(entry.get("border_width_pt", 1.0)),
        badge_fg=str(entry.get("badge_fg", "")),
        badge_bg=str(entry.get("badge_bg", "")),
    )


def _parse_document_slot(
    entry: Any, root_resolved: Path, field_name: str, default_slot_type: str = "guide"
) -> DocumentSlot:
    if isinstance(entry, str):
        path = _validate_rel_inside_root(root_resolved, entry, f"{field_name}.path")
        return DocumentSlot(path=path, slot_type=default_slot_type)
    if not isinstance(entry, dict):
        raise ManifestError(f"{field_name} must be a path string or table")
    path = _validate_rel_inside_root(root_resolved, entry.get("path"), f"{field_name}.path")
    return DocumentSlot(
        path=path,
        slot_type=str(entry.get("slot_type", default_slot_type)),
        preset=str(entry.get("preset", "")),
        engine=str(entry.get("engine", "")),
        density=str(entry.get("density", "")),
        medium=str(entry.get("medium", "")),
        large_print=bool(entry.get("large_print", False)),
        title=str(entry.get("title", "")),
    )


def _parse_edition(entry: Any, root_resolved: Path, idx: int) -> EditionSpec:
    prefix = f"curiosities[{idx}]"
    if not isinstance(entry, dict):
        raise ManifestError(f"{prefix} must be a table")
    edition_id = _validate_single_component(
        _require_str(entry.get("id"), f"{prefix}.id"),
        f"{prefix}.id",
    )
    title = _require_str(entry.get("title"), f"{prefix}.title")
    preset = _require_str(entry.get("preset"), f"{prefix}.preset")
    source_dir = _validate_rel_inside_root(
        root_resolved, entry.get("source_dir"), f"{prefix}.source_dir"
    )
    source_resolved = (root_resolved / source_dir).resolve()

    raw_chapters = entry.get("chapters", [])
    if not isinstance(raw_chapters, list):
        raise ManifestError(f"{prefix}.chapters must be a list of strings")
    chapters: list[str] = []
    for c_idx, ch in enumerate(raw_chapters):
        ch_str = _require_str(ch, f"{prefix}.chapters[{c_idx}]")
        if Path(ch_str).is_absolute() or _DRIVE_PREFIX_RE.match(ch_str):
            raise ManifestError(
                f"{prefix}.chapters[{c_idx}] must be relative: {ch_str!r}"
            )
        ch_resolved = (source_resolved / ch_str).resolve()
        if ch_resolved == root_resolved or not ch_resolved.is_relative_to(root_resolved):
            raise ManifestError(
                f"{prefix}.chapters[{c_idx}] escapes project root: {ch_str!r}"
            )
        chapters.append(ch_str)

    booklet_raw = entry.get("booklet_filename", "")
    booklet_filename = (
        ""
        if booklet_raw == ""
        else _validate_single_component(
            _require_str(booklet_raw, f"{prefix}.booklet_filename"),
            f"{prefix}.booklet_filename",
        )
    )

    return EditionSpec(
        id=edition_id,
        title=title,
        preset=preset,
        source_dir=source_dir,
        chapters=chapters,
        booklet_filename=booklet_filename,
        engine=str(entry.get("engine", "")),
        density=str(entry.get("density", "")),
        medium=str(entry.get("medium", "")),
        large_print=bool(entry.get("large_print", False)),
        dual_figure=bool(entry.get("dual_figure", False)),
        intro_note=str(entry.get("intro_note", "")),
        render_chapters=bool(entry.get("render_chapters", True)),
    )


def load_manifest(path: Path) -> ProjectManifest:
    """Load and validate a hyperfocused.toml manifest file."""
    manifest_path = Path(path).resolve()
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest not found: {manifest_path}")

    try:
        raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"Invalid TOML in {manifest_path}: {exc}") from exc

    schema_version = raw.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise ManifestError(
            f"Unsupported schema_version: {schema_version!r} (expected integer 1)"
        )

    root_dir = manifest_path.parent.resolve()

    project_tbl = _as_table(raw.get("project"), "project")
    slug_raw = project_tbl.get("slug", raw.get("slug", ""))
    slug = _validate_single_component(_require_str(slug_raw, "project.slug"), "project.slug")
    title = _require_str(project_tbl.get("title", raw.get("title", "")), "project.title")
    subtitle = _require_str(
        project_tbl.get("subtitle", raw.get("subtitle", "")),
        "project.subtitle",
        allow_empty=True,
    )
    author = _require_str(
        project_tbl.get("author", raw.get("author", "")),
        "project.author",
        allow_empty=True,
    )
    lang = _require_str(project_tbl.get("lang", raw.get("lang", "en")), "project.lang")
    baseline_date = _require_str(
        project_tbl.get("baseline_date", raw.get("baseline_date", "")),
        "project.baseline_date",
        allow_empty=True,
    )

    paths_tbl = _as_table(raw.get("paths"), "paths")
    output_dir_raw = paths_tbl.get("output_dir", raw.get("output_dir", "output"))
    assets_dir_raw = paths_tbl.get("assets_dir", raw.get("assets_dir", "assets"))
    profiles_dir_raw = paths_tbl.get("profiles_dir", raw.get("profiles_dir", "profiles"))

    output_dir = _validate_output_dir(root_dir, output_dir_raw)
    assets_dir = _validate_rel_inside_root(root_dir, assets_dir_raw, "paths.assets_dir")
    profiles_dir = _validate_rel_inside_root(root_dir, profiles_dir_raw, "paths.profiles_dir")

    documents: list[DocumentSlot] = []
    diataxis_tbl = _as_table(raw.get("diataxis"), "diataxis")
    for slot_key, slot_val in diataxis_tbl.items():
        documents.append(
            _parse_document_slot(
                slot_val,
                root_dir,
                f"diataxis.{slot_key}",
                default_slot_type=slot_key,
            )
        )

    raw_docs = raw.get("documents", [])
    if raw_docs is not None:
        if not isinstance(raw_docs, list):
            raise ManifestError("documents must be an array of tables")
        for idx, doc_entry in enumerate(raw_docs):
            documents.append(_parse_document_slot(doc_entry, root_dir, f"documents[{idx}]"))

    raw_curiosities = raw.get("curiosities", [])
    if raw_curiosities is None:
        raw_curiosities = []
    if not isinstance(raw_curiosities, list):
        raise ManifestError("curiosities must be an array of tables")
    curiosities = [
        _parse_edition(entry, root_dir, idx) for idx, entry in enumerate(raw_curiosities)
    ]

    lint_tbl = dict(_as_table(raw.get("lint"), "lint"))
    extra_pii_raw = lint_tbl.get("extra_pii_patterns", [])
    if not isinstance(extra_pii_raw, list):
        raise ManifestError("lint.extra_pii_patterns must be a list of regex strings")
    for idx, pat in enumerate(extra_pii_raw):
        pat_str = _require_str(pat, f"lint.extra_pii_patterns[{idx}]")
        try:
            re.compile(pat_str)
        except re.error as exc:
            raise ManifestError(
                f"Invalid regex in lint.extra_pii_patterns[{idx}]: {exc}"
            ) from exc

    render_tbl = dict(_as_table(raw.get("render"), "render"))

    mermaid_raw = _as_table(raw.get("mermaid_map"), "mermaid_map")
    mermaid_map: dict[str, str] = {}
    for diagram_id, target in mermaid_raw.items():
        key = _require_str(diagram_id, "mermaid_map key")
        val = _validate_rel_inside_root(root_dir, target, f"mermaid_map.{key}")
        mermaid_map[key] = val

    raw_callouts = raw.get("callouts", [])
    if raw_callouts is None:
        raw_callouts = []
    if not isinstance(raw_callouts, list):
        raise ManifestError("callouts must be an array of tables")
    callouts = [_parse_callout(entry, idx) for idx, entry in enumerate(raw_callouts)]

    urls_tbl = dict(_as_table(raw.get("urls"), "urls"))
    publish_tbl = dict(_as_table(raw.get("publish"), "publish"))

    return ProjectManifest(
        schema_version=schema_version,
        root_dir=root_dir,
        slug=slug,
        title=title,
        subtitle=subtitle,
        author=author,
        lang=lang,
        baseline_date=baseline_date,
        output_dir=output_dir,
        assets_dir=assets_dir,
        profiles_dir=profiles_dir,
        documents=documents,
        curiosities=curiosities,
        lint=lint_tbl,
        render=render_tbl,
        mermaid_map=mermaid_map,
        callouts=callouts,
        urls=urls_tbl,
        publish=publish_tbl,
        raw=raw,
    )
