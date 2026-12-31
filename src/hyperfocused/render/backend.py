"""Render backend protocol, options, result models, and engine/standard validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from hyperfocused.parse.ir import Booklet, Document
from hyperfocused.presets.schema import Preset

VALID_ENGINES = frozenset({"chrome", "typst"})
VALID_PDF_STANDARDS = frozenset({"", "ua-1"})


@dataclass(frozen=True)
class RenderOptions:
    medium: str = "screen"
    density: str = "standard"
    large_print: bool = False
    page_size: str = "A4"
    pdf_standard: str = "ua-1"
    generate_outlines: bool = True
    ink_mode: str = "rgb"
    allow_raw_mermaid: bool = False
    strict: bool = False
    project_root: Path | None = None
    title_override: str = ""
    subtitle_override: str = ""
    author_override: str = ""
    lang_override: str = "en"


@dataclass(frozen=True)
class RenderResult:
    out_path: Path
    engine: str
    pages: int = 0
    pdf_standard: str = ""
    stderr: str = ""
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class RenderBackend(Protocol):
    name: str

    def is_available(self) -> tuple[bool, str]: ...

    def render(
        self,
        target: Document | Booklet,
        preset: Preset,
        out_path: Path,
        opts: RenderOptions,
    ) -> RenderResult: ...


def _validate_engine_name(name: str, source: str) -> str:
    normalized = name.strip().lower()
    if normalized not in VALID_ENGINES:
        raise ValueError(
            f"Unknown render engine {name!r} from {source} "
            f"(expected one of {sorted(VALID_ENGINES)})"
        )
    return normalized


def resolve_engine(
    preset: Preset,
    *,
    cli_engine: str = "",
    edition_engine: str = "",
    manifest_default: str = "chrome",
) -> str:
    """Resolve render engine with strict precedence and preset enforcement.

    Precedence: CLI > edition > preset.engine.enforce > preset.engine.default > manifest_default.
    If preset.engine.enforce is set, attempting to override it via CLI or edition raises ValueError.
    """
    enforced = preset.engine.enforce.strip().lower()
    if enforced:
        _validate_engine_name(enforced, f"preset:{preset.slug}.engine.enforce")

    cli_norm = _validate_engine_name(cli_engine, "cli") if cli_engine.strip() else ""
    edition_norm = (
        _validate_engine_name(edition_engine, "edition") if edition_engine.strip() else ""
    )

    if enforced:
        if cli_norm and cli_norm != enforced:
            raise ValueError(
                f"Preset {preset.slug!r} enforces engine {enforced!r}; "
                f"CLI override {cli_norm!r} is not allowed"
            )
        if edition_norm and edition_norm != enforced:
            raise ValueError(
                f"Preset {preset.slug!r} enforces engine {enforced!r}; "
                f"edition override {edition_norm!r} is not allowed"
            )
        return enforced

    if cli_norm:
        return cli_norm
    if edition_norm:
        return edition_norm
    if preset.engine.default.strip():
        return _validate_engine_name(preset.engine.default, f"preset:{preset.slug}.engine.default")
    return _validate_engine_name(manifest_default, "manifest")


def validate_pdf_standard(std: str, engine: str) -> str:
    """Validate requested PDF standard for the chosen engine."""
    _validate_engine_name(engine, "validate_pdf_standard")
    normalized = std.strip().lower()
    if normalized == "ua-2":
        raise ValueError(
            "PDF/UA-2 ('ua-2') is not supported: Typst 0.15 supports PDF/UA-1 ('ua-1'), not 'ua-2'"
        )
    if normalized not in VALID_PDF_STANDARDS:
        raise ValueError(
            f"Unsupported pdf_standard {std!r} (expected 'ua-1' or empty string)"
        )
    return normalized
