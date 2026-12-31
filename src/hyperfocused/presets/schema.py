"""Preset schema, inheritance/merge logic, and typography resolver."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from importlib import resources
from pathlib import Path
from typing import Any

from hyperfocused.models import CalloutSpec

_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "slug",
        "display_name",
        "description",
        "extends",
        "engine",
        "page",
        "typography",
        "palette",
        "contrast",
        "callout",
        "editorial",
    }
)


class PresetError(ValueError):
    """Raised when a preset TOML is malformed, unknown, cyclic, or violates schema."""


@dataclass(frozen=True)
class ContrastRule:
    fg: str
    bg: str
    min_wcag: float = 4.5
    min_apca: float = 60.0
    is_non_text: bool = False
    label: str = ""


@dataclass(frozen=True)
class TypographySpec:
    font_body: str = "Atkinson Hyperlegible Next"
    font_head: str = "Atkinson Hyperlegible Next"
    font_mono: str = "Atkinson Hyperlegible Mono"
    base_pt: float = 10.5
    base_print_pt: float | None = None
    large_print_pt: float | None = None
    compact_pt_override: float | None = None
    lead: float = 1.45
    h1_pt: float = 20.0
    h2_pt: float = 14.5
    h3_pt: float = 11.5
    letter_em: float = 0.0
    word_em: float = 0.0
    paragraph_spacing_pt: float = 6.0
    align: str = "left"
    hyphens: bool = False
    measure_ch_min: int = 50
    measure_ch_max: int = 75
    fig_max_h_mm: float = 95.0
    table_pt: float = 9.0


@dataclass(frozen=True)
class PageSpec:
    size: str = "A4"
    margin_top_mm: float = 18.0
    margin_right_mm: float = 18.0
    margin_bottom_mm: float = 18.0
    margin_left_mm: float = 18.0
    inner_gutter_mm: float = 0.0
    outer_gutter_mm: float = 0.0
    full_bleed_bg: bool = False


@dataclass(frozen=True)
class EngineSpec:
    default: str = "chrome"
    enforce: str = ""
    pdf_standard: str = "ua-1"


@dataclass(frozen=True)
class EditorialSpec:
    words_min: int | None = None
    words_max: int | None = None
    max_para_lines: int | None = None
    max_para_words: int | None = None
    max_table_cols_warn: int | None = None
    forbid: list[str] = field(default_factory=list)
    require_sections: list[str] = field(default_factory=list)
    heading_no_skip: bool = True
    no_italics: bool = False
    no_spatial_color_only: bool = False
    bold_anchor_min_words: int | None = None
    atvd_required: bool = False
    activity_heading: str = ""
    safety_standard: str = ""
    ban_audit_tokens: bool = False
    max_kpis: int | None = None
    max_matrix_dim: int | None = None
    kids_hazard_check: bool = False
    max_pages_advisory: int | None = None
    sentence_len_mean_min: float | None = None
    sentence_len_mean_max: float | None = None
    sentence_len_warn: int | None = None


_EDITORIAL_KEYS = frozenset(f.name for f in fields(EditorialSpec))


@dataclass(frozen=True)
class Preset:
    schema_version: int
    slug: str
    display_name: str
    description: str
    extends: str
    engine: EngineSpec
    page: PageSpec
    typography: TypographySpec
    palette: dict[str, str]
    contrast: list[ContrastRule]
    callouts: list[CalloutSpec]
    editorial: EditorialSpec
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResolvedTypography:
    font_body: str
    font_head: str
    font_mono: str
    base_pt: float
    lead: float
    h1_pt: float
    h2_pt: float
    h3_pt: float
    letter_em: float
    word_em: float
    paragraph_spacing_pt: float
    align: str
    hyphens: bool
    measure_ch_min: int
    measure_ch_max: int
    fig_max_h_mm: float
    table_pt: float
    medium: str
    density: str
    large_print: bool


def _deep_merge_dicts(base: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, val in child.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(merged[key], val)
        else:
            merged[key] = val
    return merged


def _merge_keyed_list(
    base_items: list[dict[str, Any]],
    child_items: list[dict[str, Any]],
    key_fn: Any,
    label: str,
) -> list[dict[str, Any]]:
    ordered: dict[Any, dict[str, Any]] = {}
    for item in base_items:
        if not isinstance(item, dict):
            raise PresetError(f"{label} entries must be tables")
        ordered[key_fn(item)] = dict(item)
    for item in child_items:
        if not isinstance(item, dict):
            raise PresetError(f"{label} entries must be tables")
        key = key_fn(item)
        if key in ordered:
            ordered[key] = _deep_merge_dicts(ordered[key], item)
        else:
            ordered[key] = dict(item)
    return list(ordered.values())


def merge_preset_dicts(base: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """Merge a child preset dict onto a base preset dict per schema rules."""
    unknown_child = set(child.keys()) - _ALLOWED_TOP_LEVEL_KEYS
    if unknown_child:
        raise PresetError(f"Unknown preset top-level keys: {sorted(unknown_child)}")

    merged: dict[str, Any] = dict(base)
    for table_key in ("engine", "page", "typography", "palette", "editorial"):
        base_tbl = base.get(table_key, {})
        child_tbl = child.get(table_key, {})
        if not isinstance(base_tbl, dict) or not isinstance(child_tbl, dict):
            raise PresetError(f"[{table_key}] must be a TOML table")
        if table_key == "editorial":
            unknown_ed = set(child_tbl.keys()) - _EDITORIAL_KEYS
            if unknown_ed:
                raise PresetError(f"Unknown [editorial] keys: {sorted(unknown_ed)}")
        merged[table_key] = _deep_merge_dicts(base_tbl, child_tbl)

    base_contrast = base.get("contrast", [])
    child_contrast = child.get("contrast", [])
    if not isinstance(base_contrast, list) or not isinstance(child_contrast, list):
        raise PresetError("[[contrast]] must be an array of tables")
    merged["contrast"] = _merge_keyed_list(
        base_contrast,
        child_contrast,
        lambda c: (str(c.get("fg", "")), str(c.get("bg", ""))),
        "contrast",
    )

    base_callout = base.get("callout", [])
    child_callout = child.get("callout", [])
    if not isinstance(base_callout, list) or not isinstance(child_callout, list):
        raise PresetError("[[callout]] must be an array of tables")
    merged["callout"] = _merge_keyed_list(
        base_callout,
        child_callout,
        lambda c: str(c.get("kind", "")).upper(),
        "callout",
    )

    for scalar_key in ("schema_version", "slug", "display_name", "description", "extends"):
        if scalar_key in child:
            merged[scalar_key] = child[scalar_key]

    return merged


def _load_default_callouts_raw() -> list[dict[str, Any]]:
    """Load shared default [[callout]] tables from presets/alerts.toml."""
    try:
        alerts_res = resources.files("hyperfocused.presets").joinpath("alerts.toml")
    except ModuleNotFoundError:
        return []
    if not alerts_res.is_file():
        return []
    try:
        data = tomllib.loads(alerts_res.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise PresetError(f"Invalid TOML in alerts.toml: {exc}") from exc
    raw_callouts = data.get("callout", [])
    if not isinstance(raw_callouts, list):
        raise PresetError("alerts.toml [[callout]] must be an array of tables")
    return [dict(item) for item in raw_callouts]


def _build_callout_specs(raw_callouts: list[dict[str, Any]]) -> list[CalloutSpec]:
    return [
        CalloutSpec(
            kind=str(item["kind"]).upper(),
            label=str(item.get("label", "")),
            fg=str(item.get("fg", "#111111")),
            bg=str(item.get("bg", "#f5f5f5")),
            border=str(item.get("border", "#666666")),
            icon=str(item.get("icon", "info")),
            title_match=str(item.get("title_match", "")),
            block_role=str(item.get("block_role", "")),
            safety_triangle=bool(item.get("safety_triangle", False)),
            sticky=bool(item.get("sticky", False)),
            border_width_pt=float(item.get("border_width_pt", 1.0)),
            badge_fg=str(item.get("badge_fg", "")),
            badge_bg=str(item.get("badge_bg", "")),
        )
        for item in raw_callouts
    ]


def _build_preset(data: dict[str, Any], default_slug: str) -> Preset:
    unknown_top = set(data.keys()) - _ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        raise PresetError(f"Unknown preset top-level keys: {sorted(unknown_top)}")

    schema_version = data.get("schema_version", 1)
    if isinstance(schema_version, bool) or schema_version != 1:
        raise PresetError(f"Unsupported preset schema_version: {schema_version!r}")

    ed_raw = data.get("editorial", {})
    if not isinstance(ed_raw, dict):
        raise PresetError("[editorial] must be a table")
    unknown_ed = set(ed_raw.keys()) - _EDITORIAL_KEYS
    if unknown_ed:
        raise PresetError(f"Unknown [editorial] keys: {sorted(unknown_ed)}")

    eng_raw = data.get("engine", {})
    page_raw = data.get("page", {})
    typo_raw = data.get("typography", {})
    pal_raw = data.get("palette", {})

    contrast_rules = [
        ContrastRule(
            fg=str(item["fg"]),
            bg=str(item["bg"]),
            min_wcag=float(item.get("min_wcag", 4.5)),
            min_apca=float(item.get("min_apca", 60.0)),
            is_non_text=bool(item.get("is_non_text", False)),
            label=str(item.get("label", "")),
        )
        for item in data.get("contrast", [])
    ]

    callouts = _build_callout_specs(data.get("callout", []))

    return Preset(
        schema_version=schema_version,
        slug=str(data.get("slug", default_slug)),
        display_name=str(data.get("display_name", default_slug)),
        description=str(data.get("description", "")),
        extends=str(data.get("extends", "")),
        engine=EngineSpec(**eng_raw),
        page=PageSpec(**page_raw),
        typography=TypographySpec(**typo_raw),
        palette={str(k): str(v) for k, v in pal_raw.items()},
        contrast=contrast_rules,
        callouts=callouts,
        editorial=EditorialSpec(**ed_raw),
        raw=data,
    )


def _builtin_profile_names() -> dict[str, Any]:
    try:
        profiles_root = resources.files("hyperfocused.presets").joinpath("profiles")
    except ModuleNotFoundError:
        return {}
    if not profiles_root.is_dir():
        return {}
    found: dict[str, Any] = {}
    for entry in profiles_root.iterdir():
        if entry.name.endswith(".toml"):
            found[entry.name[:-5]] = entry
    return found


def _read_toml_dict(path_or_res: Any, label: str) -> dict[str, Any]:
    try:
        text = path_or_res.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PresetError(f"Invalid TOML in preset {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise PresetError(f"Preset {label} must parse to a TOML table")
    unknown_top = set(data.keys()) - _ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        raise PresetError(f"Unknown keys in preset {label}: {sorted(unknown_top)}")
    ed = data.get("editorial", {})
    if isinstance(ed, dict):
        unknown_ed = set(ed.keys()) - _EDITORIAL_KEYS
        if unknown_ed:
            raise PresetError(f"Unknown [editorial] keys in preset {label}: {sorted(unknown_ed)}")
    return data


def _validate_preset_slug(slug: str) -> str:
    if not isinstance(slug, str) or not slug or "\x00" in slug:
        raise PresetError(f"Invalid preset slug: {slug!r}")
    if slug in {".", ".."} or slug.strip() != slug:
        raise PresetError(f"Invalid preset slug: {slug!r}")
    if "/" in slug or "\\" in slug or Path(slug).name != slug:
        raise PresetError(f"Preset slug must be a single path component: {slug!r}")
    return slug


def _resolve_raw_preset(
    slug: str,
    *,
    profiles_dir: Path | None,
    builtins: dict[str, Any],
    visiting: tuple[str, ...],
) -> dict[str, Any]:
    _validate_preset_slug(slug)
    if slug in visiting:
        cycle = " -> ".join((*visiting, slug))
        raise PresetError(f"Cyclic preset inheritance detected: {cycle}")
    chain = (*visiting, slug)

    override_path: Path | None = None
    if profiles_dir is not None:
        candidate = Path(profiles_dir) / f"{slug}.toml"
        if candidate.is_file():
            override_path = candidate

    builtin_res = builtins.get(slug)

    if override_path is not None and builtin_res is not None:
        base_data = _resolve_raw_preset(
            slug, profiles_dir=None, builtins=builtins, visiting=visiting
        )
        overlay_data = _read_toml_dict(override_path, str(override_path))
        if overlay_data.get("extends") and overlay_data["extends"] != slug:
            parent_data = _resolve_raw_preset(
                str(overlay_data["extends"]),
                profiles_dir=profiles_dir,
                builtins=builtins,
                visiting=chain,
            )
            base_data = merge_preset_dicts(parent_data, base_data)
        return merge_preset_dicts(base_data, overlay_data)

    if override_path is not None:
        data = _read_toml_dict(override_path, str(override_path))
        parent_slug = str(data.get("extends", "")).strip()
        if not parent_slug:
            raise PresetError(
                f"Custom preset {slug!r} in {override_path} must declare 'extends'"
            )
        parent_data = _resolve_raw_preset(
            parent_slug, profiles_dir=profiles_dir, builtins=builtins, visiting=chain
        )
        return merge_preset_dicts(parent_data, data)

    if builtin_res is None:
        raise PresetError(f"Unknown preset: {slug!r}")

    data = _read_toml_dict(builtin_res, f"builtin:{slug}")
    parent_slug = str(data.get("extends", "")).strip()
    if not parent_slug:
        default_callouts = _load_default_callouts_raw()
        if default_callouts:
            merged = dict(data)
            own_callouts = data.get("callout", [])
            if not isinstance(own_callouts, list):
                raise PresetError(f"[[callout]] must be an array of tables in builtin:{slug}")
            merged["callout"] = _merge_keyed_list(
                default_callouts,
                own_callouts,
                lambda c: str(c.get("kind", "")).upper(),
                "callout",
            )
            return merged
        return data
    parent_data = _resolve_raw_preset(
        parent_slug, profiles_dir=profiles_dir, builtins=builtins, visiting=chain
    )
    return merge_preset_dicts(parent_data, data)


def load_preset_from_dicts(
    slug: str,
    sources: dict[str, dict[str, Any]],
    *,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> Preset:
    """Resolve and validate a preset from in-memory dicts (useful for tests)."""
    override_map = overrides or {}

    def _resolve(name: str, visiting: tuple[str, ...], allow_override: bool = True) -> dict[str, Any]:
        if name in visiting:
            raise PresetError(f"Cyclic preset inheritance detected: {' -> '.join((*visiting, name))}")
        chain = (*visiting, name)

        if allow_override and name in override_map and name in sources:
            base = _resolve(name, visiting, allow_override=False)
            return merge_preset_dicts(base, override_map[name])

        if allow_override and name in override_map:
            data = override_map[name]
            parent = str(data.get("extends", "")).strip()
            if not parent:
                raise PresetError(f"Custom preset {name!r} must declare 'extends'")
            return merge_preset_dicts(_resolve(parent, chain), data)

        if name not in sources:
            raise PresetError(f"Unknown preset: {name!r}")
        data = sources[name]
        parent = str(data.get("extends", "")).strip()
        if not parent:
            return merge_preset_dicts({}, data)
        return merge_preset_dicts(_resolve(parent, chain), data)

    return _build_preset(_resolve(slug, ()), default_slug=slug)


def load_preset(slug: str, *, profiles_dir: Path | None = None) -> Preset:
    """Load a built-in preset (or project override/extension) by slug."""
    builtins = _builtin_profile_names()
    data = _resolve_raw_preset(slug, profiles_dir=profiles_dir, builtins=builtins, visiting=())
    return _build_preset(data, default_slug=slug)


def list_presets(*, profiles_dir: Path | None = None) -> list[str]:
    """Return sorted available preset slugs (excluding `base`)."""
    names = set(_builtin_profile_names().keys())
    if profiles_dir is not None:
        pdir = Path(profiles_dir)
        if pdir.is_dir():
            for entry in pdir.iterdir():
                if entry.is_file() and entry.suffix == ".toml":
                    names.add(entry.stem)
    names.discard("base")
    return sorted(names)


def load_alerts(preset: Preset | None = None) -> list[CalloutSpec]:
    """Return callout specs from a preset, or defaults from `alerts.toml` when omitted."""
    if preset is not None:
        return list(preset.callouts)
    return _build_callout_specs(_load_default_callouts_raw())


def resolve_typography(
    preset: Preset,
    *,
    medium: str = "screen",
    density: str = "standard",
    large_print: bool = False,
) -> ResolvedTypography:
    """Resolve effective typography values for medium, density, and large-print mode."""
    if medium not in {"screen", "print"}:
        raise ValueError(f"Invalid medium {medium!r} (expected 'screen' or 'print')")
    if density not in {"compact", "standard", "airy"}:
        raise ValueError(
            f"Invalid density {density!r} (expected 'compact', 'standard', or 'airy')"
        )
    if large_print and density != "standard":
        raise ValueError("large_print=True cannot be combined with density != 'standard'")

    t = preset.typography
    if large_print:
        base_pt = t.large_print_pt if t.large_print_pt is not None else t.base_pt + 2.5
    elif medium == "print" and t.base_print_pt is not None:
        base_pt = t.base_print_pt
    else:
        base_pt = t.base_pt

    lead = t.lead
    fig_max_h_mm = t.fig_max_h_mm

    if density == "compact":
        pt = t.compact_pt_override if t.compact_pt_override is not None else base_pt - 0.6
        lead = lead - 0.08
        fig_max_h_mm = fig_max_h_mm - 16.0
    elif density == "airy":
        pt = base_pt + 0.5
        lead = lead + 0.08
        fig_max_h_mm = fig_max_h_mm + 8.0
    else:
        pt = base_pt

    pt = max(8.5, round(pt, 2))
    lead = max(1.0, round(lead, 3))
    fig_max_h_mm = max(20.0, round(fig_max_h_mm, 2))

    return ResolvedTypography(
        font_body=t.font_body,
        font_head=t.font_head,
        font_mono=t.font_mono,
        base_pt=pt,
        lead=lead,
        h1_pt=t.h1_pt,
        h2_pt=t.h2_pt,
        h3_pt=t.h3_pt,
        letter_em=t.letter_em,
        word_em=t.word_em,
        paragraph_spacing_pt=t.paragraph_spacing_pt,
        align=t.align,
        hyphens=t.hyphens,
        measure_ch_min=t.measure_ch_min,
        measure_ch_max=t.measure_ch_max,
        fig_max_h_mm=fig_max_h_mm,
        table_pt=t.table_pt,
        medium=medium,
        density=density,
        large_print=large_print,
    )
