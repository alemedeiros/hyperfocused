"""Shared frozen data models and enums for hyperfocused."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any


class ExitCode(IntEnum):
    OK = 0
    FAIL = 1
    USAGE = 2
    MISSING_DEP = 3
    EXTERNAL_FAIL = 4


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: Severity
    message: str
    path: str = ""
    line: int = 0
    col: int = 0
    context: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity.value,
            "message": self.message,
            "path": self.path,
            "line": self.line,
            "col": self.col,
            "context": self.context,
        }


@dataclass(frozen=True)
class AuditReport:
    tool: str
    ok: bool
    findings: list[Finding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "ok": self.ok,
            "findings": [f.to_dict() for f in self.findings],
            "metrics": dict(self.metrics),
        }


@dataclass(frozen=True)
class CalloutSpec:
    kind: str
    label: str
    fg: str
    bg: str
    border: str
    icon: str = "info"
    title_match: str = ""
    block_role: str = ""
    safety_triangle: bool = False
    sticky: bool = False
    border_width_pt: float = 1.0
    badge_fg: str = ""
    badge_bg: str = ""


@dataclass(frozen=True)
class DocumentSlot:
    path: str
    slot_type: str = "guide"
    preset: str = ""
    engine: str = ""
    density: str = ""
    medium: str = ""
    large_print: bool = False
    title: str = ""


@dataclass(frozen=True)
class EditionSpec:
    id: str
    title: str
    preset: str
    source_dir: str
    chapters: list[str] = field(default_factory=list)
    booklet_filename: str = ""
    engine: str = ""
    density: str = ""
    medium: str = ""
    large_print: bool = False
    dual_figure: bool = False
    intro_note: str = ""
    render_chapters: bool = True


@dataclass(frozen=True)
class ProjectManifest:
    schema_version: int
    root_dir: Path
    slug: str
    title: str
    subtitle: str
    author: str
    lang: str
    baseline_date: str
    output_dir: str
    assets_dir: str
    profiles_dir: str
    documents: list[DocumentSlot]
    curiosities: list[EditionSpec]
    lint: dict[str, Any]
    render: dict[str, Any]
    mermaid_map: dict[str, str]
    callouts: list[CalloutSpec]
    urls: dict[str, Any]
    publish: dict[str, Any]
    raw: dict[str, Any]
