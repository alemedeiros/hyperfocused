"""Frozen Intermediate Representation (IR) for parsed documents and math AST."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeAlias

from hyperfocused.models import Finding

# --- Math AST (15 frozen variants) ---


@dataclass(frozen=True)
class Num:
    value: str


@dataclass(frozen=True)
class Ident:
    name: str


@dataclass(frozen=True)
class Sym:
    name: str


@dataclass(frozen=True)
class Op:
    symbol: str


@dataclass(frozen=True)
class Group:
    items: tuple[MathNode, ...]


@dataclass(frozen=True)
class Frac:
    num: MathNode
    den: MathNode


@dataclass(frozen=True)
class Sqrt:
    radicand: MathNode
    index: MathNode | None = None


@dataclass(frozen=True)
class Script:
    base: MathNode
    sub: MathNode | None = None
    sup: MathNode | None = None


@dataclass(frozen=True)
class BigOp:
    op: str
    lower: MathNode | None = None
    upper: MathNode | None = None
    body: MathNode | None = None


@dataclass(frozen=True)
class Delim:
    left: str
    right: str
    body: MathNode


@dataclass(frozen=True)
class MathText:
    text: str


@dataclass(frozen=True)
class Style:
    style: str
    body: MathNode


@dataclass(frozen=True)
class Accent:
    accent: str
    body: MathNode


@dataclass(frozen=True)
class Matrix:
    rows: tuple[tuple[MathNode, ...], ...]
    delim: str = "pmatrix"


@dataclass(frozen=True)
class Cases:
    rows: tuple[tuple[MathNode, MathNode | None], ...]


MathNode: TypeAlias = (
    Num
    | Ident
    | Sym
    | Op
    | Group
    | Frac
    | Sqrt
    | Script
    | BigOp
    | Delim
    | MathText
    | Style
    | Accent
    | Matrix
    | Cases
)


# --- Inline Nodes ---


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Strong:
    inlines: tuple[InlineNode, ...]


@dataclass(frozen=True)
class Emph:
    inlines: tuple[InlineNode, ...]


@dataclass(frozen=True)
class CodeSpan:
    text: str


@dataclass(frozen=True)
class Link:
    href: str
    title: str
    inlines: tuple[InlineNode, ...]
    kind: str = "external"


@dataclass(frozen=True)
class ImageInline:
    src: str
    alt: str


@dataclass(frozen=True)
class MathInline:
    raw: str
    ast: MathNode | None = None
    alt: str = ""
    alt_explicit: bool = False


@dataclass(frozen=True)
class LineBreak:
    soft: bool = True


InlineNode: TypeAlias = (
    Text | Strong | Emph | CodeSpan | Link | ImageInline | MathInline | LineBreak
)


# --- Block Nodes ---


@dataclass(frozen=True)
class Heading:
    level: int
    inlines: tuple[InlineNode, ...]
    raw_text: str
    line: int = 0


@dataclass(frozen=True)
class Para:
    inlines: tuple[InlineNode, ...]
    line: int = 0


@dataclass(frozen=True)
class Alert:
    kind: str
    title_inlines: tuple[InlineNode, ...]
    blocks: tuple[BlockNode, ...]
    line: int = 0


@dataclass(frozen=True)
class ListItem:
    checked: bool | None
    blocks: tuple[BlockNode, ...]
    line: int = 0


@dataclass(frozen=True)
class ListBlock:
    ordered: bool
    start: int
    items: tuple[ListItem, ...]
    line: int = 0


@dataclass(frozen=True)
class Table:
    headers: tuple[tuple[InlineNode, ...], ...]
    alignments: tuple[str, ...]
    rows: tuple[tuple[tuple[InlineNode, ...], ...], ...]
    size_class: str = "normal"
    is_short: bool = False
    line: int = 0


@dataclass(frozen=True)
class Figure:
    src: str
    alt: str
    caption_inlines: tuple[InlineNode, ...] = ()
    line: int = 0


@dataclass(frozen=True)
class MathBlock:
    raw: str
    ast: MathNode | None = None
    alt: str = ""
    alt_explicit: bool = False
    line: int = 0


@dataclass(frozen=True)
class CodeBlock:
    lang: str
    text: str
    line: int = 0


@dataclass(frozen=True)
class MermaidBlock:
    diagram_id: str
    raw: str
    svg_bytes: bytes | None = None
    line: int = 0


@dataclass(frozen=True)
class ThematicBreak:
    line: int = 0


@dataclass(frozen=True)
class ActivityBox:
    title: str
    blocks: tuple[BlockNode, ...]
    line: int = 0


BlockNode: TypeAlias = (
    Heading
    | Para
    | Alert
    | ListBlock
    | Table
    | Figure
    | MathBlock
    | CodeBlock
    | MermaidBlock
    | ThematicBreak
    | ActivityBox
)


# --- Document Containers ---


@dataclass(frozen=True)
class Document:
    meta: dict[str, Any]
    title: str
    blocks: tuple[BlockNode, ...]
    nav_footer: tuple[Link, ...] = ()
    source_path: Path | None = None
    diagnostics: tuple[Finding, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Booklet:
    title: str
    subtitle: str
    meta: dict[str, Any]
    intro_note: str
    chapters: tuple[Document, ...]
