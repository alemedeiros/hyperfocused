"""Sandboxed Typst PDF/UA-1 emitter and RenderBackend implementation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from urllib.parse import urlparse

from hyperfocused.models import CalloutSpec
from hyperfocused.parse.ir import (
    Accent,
    ActivityBox,
    Alert,
    BigOp,
    BlockNode,
    Booklet,
    Cases,
    CodeBlock,
    CodeSpan,
    Delim,
    Document,
    Emph,
    Figure,
    Frac,
    Group,
    Heading,
    Ident,
    ImageInline,
    InlineNode,
    LineBreak,
    Link,
    ListBlock,
    ListItem,
    MathBlock,
    MathInline,
    MathNode,
    MathText,
    Matrix,
    MermaidBlock,
    Num,
    Op,
    Para,
    Script,
    Sqrt,
    Strong,
    Style,
    Sym,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.presets.schema import Preset, ResolvedTypography, resolve_typography
from hyperfocused.render.backend import RenderOptions, RenderResult, validate_pdf_standard
from hyperfocused.svgsafe import sanitize_svg

MIN_TYPST_VERSION = (0, 14, 2)
DEFAULT_COMPILE_TIMEOUT_S = 90
_ALLOWED_ASSET_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg"})
_ALLOWED_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
_SAFETY_STICKY_KINDS = frozenset({"DANGER", "WARNING", "CAUTION"})
_VERSION_RE = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\b")
_BCP47_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_CMYK_COLOR_RE = re.compile(
    r"^cmyk\(\s*\d+(?:\.\d+)?%\s*,\s*\d+(?:\.\d+)?%\s*,\s*\d+(?:\.\d+)?%\s*,\s*\d+(?:\.\d+)?%\s*\)$"
)
_SAFE_SIMPLE_MATH_RE = re.compile(r"^[A-Za-z0-9\s+\-*/=^_.,()<>|!']+$")
_STR_ESCAPE_RE = re.compile(r'[\\"\n\r\t\x00]')
_STR_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\x00": "\\u{0}",
}
_MARKUP_ESCAPE_RE = re.compile(r"([\\#$*_`<>@=\-+/\~\[\]])")

_PAPER_SIZES = {
    "a3": "a3",
    "a4": "a4",
    "a5": "a5",
    "letter": "us-letter",
    "us-letter": "us-letter",
    "legal": "us-legal",
    "us-legal": "us-legal",
    "tabloid": "us-tabloid",
    "us-tabloid": "us-tabloid",
}

_DEFAULT_ALERTS: dict[str, CalloutSpec] = {
    "DANGER": CalloutSpec(
        kind="DANGER",
        label="DANGER",
        fg="#7f1d1d",
        bg="#fef2f2",
        border="#b91c1c",
        icon="danger",
        safety_triangle=True,
        sticky=True,
        border_width_pt=3.0,
        badge_fg="#ffffff",
        badge_bg="#b91c1c",
    ),
    "WARNING": CalloutSpec(
        kind="WARNING",
        label="WARNING",
        fg="#7c2d12",
        bg="#fff7ed",
        border="#c2410c",
        icon="warning",
        safety_triangle=True,
        sticky=True,
        border_width_pt=3.0,
        badge_fg="#ffffff",
        badge_bg="#c2410c",
    ),
    "CAUTION": CalloutSpec(
        kind="CAUTION",
        label="CAUTION",
        fg="#713f12",
        bg="#fefce8",
        border="#a16207",
        icon="caution",
        safety_triangle=True,
        sticky=True,
        border_width_pt=2.5,
        badge_fg="#111827",
        badge_bg="#facc15",
    ),
    "NOTICE": CalloutSpec(
        kind="NOTICE",
        label="NOTICE",
        fg="#1e3a8a",
        bg="#eff6ff",
        border="#1d4ed8",
        icon="notice",
        safety_triangle=False,
        sticky=False,
        border_width_pt=2.5,
        badge_fg="#ffffff",
        badge_bg="#1d4ed8",
    ),
    "NOTE": CalloutSpec(
        kind="NOTE",
        label="NOTE",
        fg="#1e3a8a",
        bg="#f0f9ff",
        border="#0369a1",
        icon="info",
        safety_triangle=False,
        sticky=False,
        border_width_pt=2.0,
    ),
    "TIP": CalloutSpec(
        kind="TIP",
        label="TIP",
        fg="#14532d",
        bg="#f0fdf4",
        border="#15803d",
        icon="tip",
        safety_triangle=False,
        sticky=False,
        border_width_pt=2.0,
    ),
    "IMPORTANT": CalloutSpec(
        kind="IMPORTANT",
        label="IMPORTANT",
        fg="#581c87",
        bg="#faf5ff",
        border="#7e22ce",
        icon="important",
        safety_triangle=False,
        sticky=False,
        border_width_pt=2.0,
    ),
}

_GREEK_AND_SYM_MAP = {
    "alpha": "alpha",
    "beta": "beta",
    "gamma": "gamma",
    "delta": "delta",
    "epsilon": "epsilon",
    "varepsilon": "epsilon.alt",
    "theta": "theta",
    "lambda": "lambda",
    "mu": "mu",
    "pi": "pi",
    "rho": "rho",
    "sigma": "sigma",
    "tau": "tau",
    "phi": "phi",
    "omega": "omega",
    "Delta": "Delta",
    "Sigma": "Sigma",
    "Omega": "Omega",
    "infty": "oo",
    "cdot": "dot.c",
    "times": "times",
    "pm": "plus.minus",
    "leq": "<=",
    "le": "<=",
    "geq": ">=",
    "ge": ">=",
    "neq": "!=",
    "ne": "!=",
    "approx": "approx",
    "to": "->",
    "rightarrow": "->",
    "leftarrow": "<-",
    "sum": "sum",
    "prod": "product",
    "int": "integral",
}

_BIG_OP_MAP = {
    "sum": "sum",
    "prod": "product",
    "int": "integral",
    "lim": "lim",
}

_ACCENT_MAP = {
    "hat": "hat",
    "bar": "macron",
    "tilde": "tilde",
    "vec": "arrow",
    "dot": "dot",
    "ddot": "dot.double",
}

_STYLE_MAP = {
    "mathbf": "bold",
    "bold": "bold",
    "mathit": "italic",
    "italic": "italic",
    "mathrm": "upright",
    "upright": "upright",
    "mathbb": "bb",
    "mathcal": "cal",
    "mathsf": "sans",
    "mathtt": "mono",
}


def escape_typst_str(s: str) -> str:
    """Escape a string for safe use inside a Typst double-quoted string literal."""
    return _STR_ESCAPE_RE.sub(lambda m: _STR_ESCAPES[m.group(0)], s)


def escape_typst_markup(s: str) -> str:
    """Escape content-mode prose to prevent Typst markup and code injection."""
    return _MARKUP_ESCAPE_RE.sub(r"\\\1", s)


def _fmt_num(val: float) -> str:
    rounded = round(float(val), 4)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:g}"


def _normalize_single_line(s: str) -> str:
    return " ".join(s.split())


def _typst_color(raw: str | None, fallback: str) -> str:
    candidate = (raw or "").strip()
    if _HEX_COLOR_RE.match(candidate):
        return f'rgb("{candidate}")'
    if _CMYK_COLOR_RE.match(candidate):
        return candidate
    return f'rgb("{fallback}")'


def _parse_lang_region(raw_lang: str) -> tuple[str, str]:
    candidate = (raw_lang or "en").strip()
    if not _BCP47_RE.match(candidate):
        return "en", ""
    parts = candidate.split("-")
    lang = parts[0].lower()
    region = ""
    if len(parts) >= 2 and len(parts[1]) == 2 and parts[1].isalpha():
        region = parts[1].upper()
    return lang, region


def _safe_paper(size: str) -> str:
    return _PAPER_SIZES.get((size or "a4").strip().lower(), "a4")


def _safe_href(href: str) -> str | None:
    stripped = href.strip()
    if not stripped or any(ord(ch) < 0x20 for ch in stripped):
        return None
    if stripped.startswith("#"):
        return stripped
    parsed = urlparse(stripped)
    if parsed.scheme:
        if parsed.scheme.lower() in _ALLOWED_LINK_SCHEMES:
            return stripped
        return None
    if stripped.startswith("//"):
        return None
    return stripped


def _resolve_alert_spec(
    kind: str,
    alerts: Sequence[CalloutSpec],
    preset: Preset,
) -> CalloutSpec:
    upper = kind.strip().upper()
    for spec in alerts:
        if spec.kind.upper() == upper:
            return spec
    for spec in preset.callouts:
        if spec.kind.upper() == upper:
            return spec
    if upper in _DEFAULT_ALERTS:
        return _DEFAULT_ALERTS[upper]
    return CalloutSpec(
        kind=upper or "NOTE",
        label=(upper or "NOTE"),
        fg="#1f2937",
        bg="#f8fafc",
        border="#64748b",
        icon="info",
        safety_triangle=False,
        sticky=False,
        border_width_pt=2.0,
    )


def _plain_inlines(inlines: Sequence[InlineNode]) -> str:
    parts: list[str] = []
    for node in inlines:
        if isinstance(node, Text):
            parts.append(node.text)
        elif isinstance(node, (Strong, Emph, Link)):
            parts.append(_plain_inlines(node.inlines))
        elif isinstance(node, CodeSpan):
            parts.append(node.text)
        elif isinstance(node, ImageInline):
            parts.append(node.alt)
        elif isinstance(node, MathInline):
            parts.append(node.alt or node.raw)
        elif isinstance(node, LineBreak):
            parts.append(" ")
    return "".join(parts)


def _is_safe_simple_math(raw: str) -> bool:
    return bool(
        raw
        and _SAFE_SIMPLE_MATH_RE.match(raw)
        and "//" not in raw
        and "/*" not in raw
        and "*/" not in raw
    )


def _fallback_ast_to_typst(node: MathNode) -> str:
    if isinstance(node, Num):
        val = node.value.strip()
        return val if _is_safe_simple_math(val) else f'"{escape_typst_str(val)}"'
    if isinstance(node, Ident):
        name = node.name.strip()
        if len(name) == 1 and name.isalpha():
            return name
        if name in _GREEK_AND_SYM_MAP:
            return _GREEK_AND_SYM_MAP[name]
        if re.fullmatch(r"[A-Za-z]+", name):
            return f'"{escape_typst_str(name)}"'
        return f'"{escape_typst_str(name)}"'
    if isinstance(node, Sym):
        return _GREEK_AND_SYM_MAP.get(node.name, f'"{escape_typst_str(node.name)}"')
    if isinstance(node, Op):
        sym = node.symbol.strip()
        if sym in _GREEK_AND_SYM_MAP:
            return _GREEK_AND_SYM_MAP[sym]
        if sym in {"+", "-", "=", "<", ">", "/", "*", ",", ";", ":", "!", "|"}:
            return sym
        return f'"{escape_typst_str(sym)}"'
    if isinstance(node, Group):
        return " ".join(_fallback_ast_to_typst(item) for item in node.items)
    if isinstance(node, Frac):
        return f"frac({_fallback_ast_to_typst(node.num)}, {_fallback_ast_to_typst(node.den)})"
    if isinstance(node, Sqrt):
        rad = _fallback_ast_to_typst(node.radicand)
        if node.index is not None:
            return f"root({_fallback_ast_to_typst(node.index)}, {rad})"
        return f"sqrt({rad})"
    if isinstance(node, Script):
        base = f"({_fallback_ast_to_typst(node.base)})"
        if isinstance(node.base, (Num, Ident, Sym)):
            base = _fallback_ast_to_typst(node.base)
        out = base
        if node.sub is not None:
            out += f"_({_fallback_ast_to_typst(node.sub)})"
        if node.sup is not None:
            out += f"^({_fallback_ast_to_typst(node.sup)})"
        return out
    if isinstance(node, BigOp):
        op_name = _BIG_OP_MAP.get(node.op, f'"{escape_typst_str(node.op)}"')
        out = op_name
        if node.lower is not None:
            out += f"_({_fallback_ast_to_typst(node.lower)})"
        if node.upper is not None:
            out += f"^({_fallback_ast_to_typst(node.upper)})"
        if node.body is not None:
            out += f" {_fallback_ast_to_typst(node.body)}"
        return out
    if isinstance(node, Delim):
        left = node.left if node.left in {"(", "[", "{", "|", ""} else "("
        right = node.right if node.right in {")", "]", "}", "|", ""} else ")"
        if left and right:
            return f"lr({left} {_fallback_ast_to_typst(node.body)} {right})"
        return _fallback_ast_to_typst(node.body)
    if isinstance(node, MathText):
        return f'"{escape_typst_str(node.text)}"'
    if isinstance(node, Style):
        fn = _STYLE_MAP.get(node.style)
        inner = _fallback_ast_to_typst(node.body)
        return f"{fn}({inner})" if fn else inner
    if isinstance(node, Accent):
        fn = _ACCENT_MAP.get(node.accent, "hat")
        return f"{fn}({_fallback_ast_to_typst(node.body)})"
    if isinstance(node, Matrix):
        row_strs = [", ".join(_fallback_ast_to_typst(cell) for cell in row) for row in node.rows]
        delim_map = {
            "pmatrix": '"("',
            "bmatrix": '"["',
            "Bmatrix": '"{"',
            "vmatrix": '"|"',
            "Vmatrix": '"\u2016"',
            "matrix": "#none",
        }
        delim = delim_map.get(node.delim, '"("')
        return f"mat(delim: {delim}, {'; '.join(row_strs)})"
    if isinstance(node, Cases):
        parts = []
        for expr, cond in node.rows:
            e = _fallback_ast_to_typst(expr)
            if cond is not None:
                parts.append(f"{e} & {_fallback_ast_to_typst(cond)}")
            else:
                parts.append(e)
        return f"cases({', '.join(parts)})"
    return '""'


def _fallback_ast_to_spoken_alt(node: MathNode) -> str:
    if isinstance(node, Num):
        return node.value
    if isinstance(node, Ident):
        return node.name
    if isinstance(node, Sym):
        return node.name
    if isinstance(node, Op):
        return node.symbol
    if isinstance(node, Group):
        return " ".join(_fallback_ast_to_spoken_alt(item) for item in node.items)
    if isinstance(node, Frac):
        return f"{_fallback_ast_to_spoken_alt(node.num)} over {_fallback_ast_to_spoken_alt(node.den)}"
    if isinstance(node, Sqrt):
        if node.index is not None:
            return (
                f"{_fallback_ast_to_spoken_alt(node.index)}th root of "
                f"{_fallback_ast_to_spoken_alt(node.radicand)}"
            )
        return f"square root of {_fallback_ast_to_spoken_alt(node.radicand)}"
    if isinstance(node, Script):
        out = _fallback_ast_to_spoken_alt(node.base)
        if node.sub is not None:
            out += f" sub {_fallback_ast_to_spoken_alt(node.sub)}"
        if node.sup is not None:
            out += f" to the power of {_fallback_ast_to_spoken_alt(node.sup)}"
        return out
    if isinstance(node, BigOp):
        out = node.op
        if node.lower is not None:
            out += f" from {_fallback_ast_to_spoken_alt(node.lower)}"
        if node.upper is not None:
            out += f" to {_fallback_ast_to_spoken_alt(node.upper)}"
        if node.body is not None:
            out += f" of {_fallback_ast_to_spoken_alt(node.body)}"
        return out
    if isinstance(node, Delim):
        return f"({_fallback_ast_to_spoken_alt(node.body)})"
    if isinstance(node, MathText):
        return node.text
    if isinstance(node, Style):
        return _fallback_ast_to_spoken_alt(node.body)
    if isinstance(node, Accent):
        return f"{node.accent} {_fallback_ast_to_spoken_alt(node.body)}"
    if isinstance(node, Matrix):
        return f"{len(node.rows)}-row matrix"
    if isinstance(node, Cases):
        return "piecewise cases"
    return "mathematical expression"


def _math_to_typst_and_alt(node: MathInline | MathBlock) -> tuple[str, str]:
    typst_math = ""
    spoken_alt = node.alt.strip()

    ast_to_typst = None
    ast_to_spoken_alt = None
    try:
        from hyperfocused.parse.latex import ast_to_spoken_alt as _a2alt
        from hyperfocused.parse.latex import ast_to_typst as _a2typ

        ast_to_typst = _a2typ
        ast_to_spoken_alt = _a2alt
    except ImportError:
        pass

    if node.ast is not None:
        if ast_to_typst is not None:
            try:
                typst_math = str(ast_to_typst(node.ast)).strip()
            except (ValueError, TypeError, KeyError, AttributeError):
                typst_math = ""
        if not typst_math:
            typst_math = _fallback_ast_to_typst(node.ast).strip()

        if not spoken_alt and ast_to_spoken_alt is not None:
            try:
                spoken_alt = str(ast_to_spoken_alt(node.ast)).strip()
            except (ValueError, TypeError, KeyError, AttributeError):
                spoken_alt = ""
        if not spoken_alt:
            spoken_alt = _fallback_ast_to_spoken_alt(node.ast).strip()
    else:
        raw = node.raw.strip()
        if not raw:
            typst_math = '""'
        elif _is_safe_simple_math(raw):
            typst_math = raw
        else:
            typst_math = f'"{escape_typst_str(raw)}"'

    if typst_math.startswith("$") and typst_math.endswith("$") and len(typst_math) >= 2:
        typst_math = typst_math[1:-1].strip()
    if not typst_math:
        typst_math = '""'

    if not spoken_alt:
        spoken_alt = node.raw.strip() or "mathematical expression"
    spoken_alt = _normalize_single_line(spoken_alt) or "mathematical expression"
    return typst_math, spoken_alt


class _TypstEmitter:
    def __init__(
        self,
        preset: Preset,
        opts: RenderOptions,
        typo: ResolvedTypography,
        *,
        staged_assets: dict[str, str] | None,
        alerts: Sequence[CalloutSpec],
    ) -> None:
        self.preset = preset
        self.opts = opts
        self.typo = typo
        self.staged_assets = staged_assets or {}
        self.alerts = alerts
        self.prev_heading_level = 0
        self.heading_offset = 0

        pal = preset.palette
        self.bg_expr = _typst_color(pal.get("bg") or pal.get("background"), "#ffffff")
        raw_fg = pal.get("fg") or pal.get("ink") or pal.get("text")
        if opts.medium == "print" and opts.ink_mode == "cmyk-k100":
            self.fg_expr = "cmyk(0%, 0%, 0%, 100%)"
            self.head_fg_expr = "cmyk(0%, 0%, 0%, 100%)"
        else:
            self.fg_expr = _typst_color(raw_fg, "#1a1a1a")
            self.head_fg_expr = _typst_color(pal.get("head") or pal.get("heading") or raw_fg, "#1a1a1a")
        self.muted_expr = _typst_color(pal.get("muted") or pal.get("fg_muted"), "#4b5563")
        self.accent_expr = _typst_color(pal.get("accent") or pal.get("primary"), "#1d4ed8")
        self.border_expr = _typst_color(pal.get("border") or pal.get("rule"), "#cbd5e1")
        self.surface_expr = _typst_color(pal.get("surface") or pal.get("code_bg"), "#f1f5f9")
        self.link_expr = _typst_color(pal.get("link") or pal.get("accent") or pal.get("primary"), "#1d4ed8")

    def _asset_path(self, src: str) -> str:
        return self.staged_assets.get(src, src)

    def _emit_preamble(self, title: str, author: str, raw_lang: str, *, is_booklet: bool) -> str:
        safe_title = escape_typst_str(_normalize_single_line(title) or "Untitled Document")
        safe_author = escape_typst_str(_normalize_single_line(author))
        lang, region = _parse_lang_region(raw_lang)
        paper = _safe_paper(self.opts.page_size or self.preset.page.size)

        page_cfg = self.preset.page
        if page_cfg.inner_gutter_mm > 0 or page_cfg.outer_gutter_mm > 0:
            inner = page_cfg.inner_gutter_mm if page_cfg.inner_gutter_mm > 0 else page_cfg.margin_left_mm
            outer = page_cfg.outer_gutter_mm if page_cfg.outer_gutter_mm > 0 else page_cfg.margin_right_mm
            margin_expr = (
                f"(inside: {_fmt_num(inner)}mm, outside: {_fmt_num(outer)}mm, "
                f"top: {_fmt_num(page_cfg.margin_top_mm)}mm, "
                f"bottom: {_fmt_num(page_cfg.margin_bottom_mm)}mm)"
            )
        else:
            margin_expr = (
                f"(top: {_fmt_num(page_cfg.margin_top_mm)}mm, "
                f"right: {_fmt_num(page_cfg.margin_right_mm)}mm, "
                f"bottom: {_fmt_num(page_cfg.margin_bottom_mm)}mm, "
                f"left: {_fmt_num(page_cfg.margin_left_mm)}mm)"
            )

        if self.opts.medium == "print":
            page_fill = "none"
        else:
            page_fill = self.bg_expr if (page_cfg.full_bleed_bg or self.bg_expr) else "none"

        footer_title = escape_typst_markup(_normalize_single_line(title) or "Untitled Document")
        footer_body = (
            f"context pdf.artifact["
            f"#if counter(page).get().first() > {1 if is_booklet else 0} ["
            f"#grid(columns: (1fr, auto), align: (left, right), "
            f"text(size: 8.5pt, fill: {self.muted_expr})[{footer_title}], "
            f'text(size: 8.5pt, fill: {self.muted_expr})[#counter(page).display("1 / 1", both: true)])'
            f"]"
            f"]"
        )

        text_args = [
            f'lang: "{lang}"',
        ]
        if region:
            text_args.append(f'region: "{region}"')
        text_args.extend(
            [
                f'font: "{escape_typst_str(self.typo.font_body)}"',
                f"size: {_fmt_num(self.typo.base_pt)}pt",
                f"fill: {self.fg_expr}",
            ]
        )
        if self.typo.word_em > 0:
            text_args.append(f"spacing: 100% + {_fmt_num(self.typo.word_em)}em")
        if self.typo.letter_em > 0:
            text_args.append(f"tracking: {_fmt_num(self.typo.letter_em)}em")
        text_args.append(f"hyphenate: {'true' if self.typo.hyphens else 'false'}")

        leading_em = max(0.2, round(self.typo.lead - 1.0, 3))
        justify = "true" if self.typo.align == "justify" else "false"

        lines = [
            f'#set document(title: "{safe_title}", author: "{safe_author}")',
            "#set page(",
            f'  paper: "{paper}",',
            f"  margin: {margin_expr},",
            f"  fill: {page_fill},",
            f"  footer: {footer_body},",
            ")",
            f"#set text({', '.join(text_args)})",
            (
                f"#set par(leading: {_fmt_num(leading_em)}em, "
                f"spacing: {_fmt_num(self.typo.paragraph_spacing_pt)}pt, justify: {justify})"
            ),
            (
                f'#show raw: set text(font: "{escape_typst_str(self.typo.font_mono)}", '
                f"size: 0.92em)"
            ),
        ]
        if self.preset.editorial.no_italics:
            lines.append('#show emph: set text(style: "normal", weight: "bold")')
        lines.extend(
            [
                (
                    f'#show heading: set text(font: "{escape_typst_str(self.typo.font_head)}", '
                    f'fill: {self.head_fg_expr}, weight: "bold")'
                ),
                "#show heading: set block(sticky: true, above: 1.4em, below: 0.6em)",
                f"#show heading.where(level: 1): set text(size: {_fmt_num(self.typo.h1_pt)}pt)",
                f"#show heading.where(level: 2): set text(size: {_fmt_num(self.typo.h2_pt)}pt)",
                f"#show heading.where(level: 3): set text(size: {_fmt_num(self.typo.h3_pt)}pt)",
                f"#show link: set text(fill: {self.link_expr})",
                "#show link: underline",
                f"#show table.cell: set text(size: {_fmt_num(self.typo.table_pt)}pt)",
                "#show figure.where(kind: table): set align(left)",
            ]
        )
        return "\n".join(lines) + "\n\n"

    def _emit_inlines(self, inlines: Sequence[InlineNode]) -> str:
        out: list[str] = []
        for node in inlines:
            if isinstance(node, Text):
                out.append(escape_typst_markup(node.text))
            elif isinstance(node, Strong):
                out.append(f"#strong[{self._emit_inlines(node.inlines)}]")
            elif isinstance(node, Emph):
                out.append(f"#emph[{self._emit_inlines(node.inlines)}]")
            elif isinstance(node, CodeSpan):
                out.append(f'#raw("{escape_typst_str(node.text)}")')
            elif isinstance(node, Link):
                safe_url = _safe_href(node.href)
                inner = self._emit_inlines(node.inlines)
                if safe_url is not None:
                    out.append(f'#link("{escape_typst_str(safe_url)}")[{inner}]')
                else:
                    out.append(inner)
            elif isinstance(node, ImageInline):
                path = escape_typst_str(self._asset_path(node.src))
                alt = escape_typst_str(_normalize_single_line(node.alt) or "Image")
                out.append(f'#image("{path}", alt: "{alt}")')
            elif isinstance(node, MathInline):
                typst_math, alt = _math_to_typst_and_alt(node)
                out.append(f'#math.equation(alt: "{escape_typst_str(alt)}", ${typst_math}$)')
            elif isinstance(node, LineBreak):
                out.append(" " if node.soft else "\\\n")
        return "".join(out)

    def _emit_checkbox(self, checked: bool) -> str:
        stroke = f"0.9pt + {self.fg_expr}"
        if checked:
            inner = (
                f"#place(top + left)[#line(start: (1.8pt, 4.6pt), end: (3.6pt, 6.6pt), "
                f"stroke: 1.2pt + {self.accent_expr})]"
                f"#place(top + left)[#line(start: (3.6pt, 6.6pt), end: (7.2pt, 2.4pt), "
                f"stroke: 1.2pt + {self.accent_expr})]"
            )
            box = (
                f"#pdf.artifact[#box(width: 9pt, height: 9pt, stroke: {stroke}, "
                f"radius: 1.5pt, baseline: 15%)[{inner}]]"
            )
            return f"{box} "
        box = (
            f"#pdf.artifact[#box(width: 9pt, height: 9pt, stroke: {stroke}, "
            f"radius: 1.5pt, baseline: 15%)[]]"
        )
        return f"{box} "

    def _emit_safety_triangle(self, fill_expr: str) -> str:
        return (
            "#pdf.artifact[#box(width: 11pt, height: 10pt, baseline: 15%)["
            f"#polygon(fill: {fill_expr}, (5.5pt, 0pt), (11pt, 10pt), (0pt, 10pt))"
            '#place(center + horizon, dy: 1.2pt)[#text(size: 6.5pt, weight: "bold", fill: white)[!]]'
            "]]"
        )

    def _emit_heading(self, node: Heading) -> str:
        desired = max(1, min(6, node.level + self.heading_offset))
        if desired > self.prev_heading_level + 1:
            effective = self.prev_heading_level + 1
        else:
            effective = desired
        self.prev_heading_level = effective
        marker = "=" * effective
        return f"{marker} {self._emit_inlines(node.inlines)}\n\n"

    def _emit_alert(self, node: Alert) -> str:
        spec = _resolve_alert_spec(node.kind, self.alerts, self.preset)
        upper_kind = spec.kind.upper()
        fg = _typst_color(spec.fg, "#1f2937")
        bg = _typst_color(spec.bg, "#f8fafc")
        border = _typst_color(spec.border, "#64748b")
        bw = max(1.0, float(spec.border_width_pt))
        is_sticky = bool(spec.sticky or upper_kind in _SAFETY_STICKY_KINDS)
        show_triangle = bool(spec.safety_triangle and upper_kind != "NOTICE")

        header_parts: list[str] = []
        if show_triangle:
            header_parts.append(self._emit_safety_triangle(border))
            header_parts.append(" ")

        label_text = spec.label.strip() or upper_kind
        if spec.badge_bg and spec.badge_fg:
            raw_badge_bg = spec.badge_bg.strip()
            if _HEX_COLOR_RE.match(raw_badge_bg) or _CMYK_COLOR_RE.match(raw_badge_bg):
                badge_bg = _typst_color(raw_badge_bg, "#64748b")
            else:
                badge_bg = border
            badge_fg = _typst_color(spec.badge_fg, "#ffffff")
            header_parts.append(
                f"#box(fill: {badge_bg}, inset: (x: 5pt, y: 2pt), radius: 2pt)["
                f'#text(size: 8.5pt, weight: "bold", fill: {badge_fg})[{escape_typst_markup(label_text)}]'
                f"]"
            )
        else:
            header_parts.append(
                f'#text(weight: "bold", fill: {fg})[{escape_typst_markup(label_text)}]'
            )

        if node.title_inlines:
            title_rendered = self._emit_inlines(node.title_inlines).strip()
            if title_rendered and _plain_inlines(node.title_inlines).strip().upper() != label_text.upper():
                header_parts.append(f' #text(weight: "bold", fill: {fg})[— {title_rendered}]')

        body_rendered = self._emit_blocks(node.blocks).strip()
        block_args = (
            "sticky: true, breakable: false, "
            if is_sticky
            else "breakable: true, "
        )
        block_args += (
            f"width: 100%, fill: {bg}, "
            f"stroke: (left: {_fmt_num(bw)}pt + {border}, rest: 0.5pt + {border}), "
            f"inset: (x: 10pt, y: 8pt), radius: 3pt"
        )
        inner = "".join(header_parts)
        if body_rendered:
            inner = f"{inner}\n\n#set text(fill: {fg})\n{body_rendered}"
        return f"#block({block_args})[\n{inner}\n]\n\n"

    def _emit_list(self, node: ListBlock) -> str:
        has_checkbox = any(item.checked is not None for item in node.items)
        item_chunks: list[str] = []
        for item in node.items:
            content = self._emit_list_item(item)
            item_chunks.append(f"[{content}]")
        joined = ",\n  ".join(item_chunks)
        if node.ordered:
            return f"#enum(start: {max(1, node.start)},\n  {joined},\n)\n\n"
        if has_checkbox:
            return f"#list(marker: none,\n  {joined},\n)\n\n"
        return f"#list(\n  {joined},\n)\n\n"

    def _emit_list_item(self, item: ListItem) -> str:
        prefix = ""
        if item.checked is not None:
            prefix = self._emit_checkbox(bool(item.checked))
        if not item.blocks:
            return prefix.rstrip()
        first = item.blocks[0]
        rest = item.blocks[1:]
        if isinstance(first, Para):
            head = f"{prefix}{self._emit_inlines(first.inlines)}"
            if not rest:
                return head
            tail = self._emit_blocks(rest).strip()
            return f"{head}\n\n{tail}"
        rendered = self._emit_blocks(item.blocks).strip()
        return f"{prefix}{rendered}"

    def _emit_table(self, node: Table) -> str:
        ncols = max(1, max([len(node.headers)] + [len(r) for r in node.rows], default=1))
        align_map = {"left": "left", "center": "center", "right": "right"}
        aligns = [
            align_map.get((node.alignments[i] if i < len(node.alignments) else "").lower(), "left")
            for i in range(ncols)
        ]
        table_lines = [
            "  table(",
            f"    columns: {ncols},",
            f"    align: ({', '.join(aligns)}),",
            f"    stroke: 0.5pt + {self.border_expr},",
            "    inset: (x: 6pt, y: 5pt),",
            f"    fill: (_, y) => if y == 0 {{ {self.surface_expr} }} else {{ none }},",
        ]
        if node.headers:
            hdr_cells = []
            for i in range(ncols):
                inlines = node.headers[i] if i < len(node.headers) else ()
                hdr_cells.append(f"[#strong[{self._emit_inlines(inlines)}]]")
            table_lines.append(f"    table.header({', '.join(hdr_cells)}),")
        for row in node.rows:
            row_cells = []
            for i in range(ncols):
                inlines = row[i] if i < len(row) else ()
                row_cells.append(f"[{self._emit_inlines(inlines)}]")
            table_lines.append(f"    {', '.join(row_cells)},")
        if not node.headers and not node.rows:
            table_lines.append("    [],")
        table_lines.append("  ),")
        body = "\n".join(table_lines)
        if node.size_class in {"wide", "dense"}:
            table_pt = max(7.5, self.typo.table_pt - 1.0)
            return (
                f"#{{\n"
                f"  show table.cell: set text(size: {_fmt_num(table_pt)}pt)\n"
                f"  figure(\n{body}\n  )\n"
                f"}}\n\n"
            )
        return f"#figure(\n{body}\n)\n\n"

    def _emit_figure(self, node: Figure) -> str:
        path = escape_typst_str(self._asset_path(node.src))
        caption_plain = _plain_inlines(node.caption_inlines).strip()
        alt = escape_typst_str(_normalize_single_line(node.alt or caption_plain) or "Figure")
        lines = [
            "#figure(",
            f'  image("{path}", alt: "{alt}", width: 100%),',
        ]
        if node.caption_inlines:
            lines.append(f"  caption: [{self._emit_inlines(node.caption_inlines)}],")
        lines.append(")\n\n")
        return "\n".join(lines)

    def _emit_mermaid(self, node: MermaidBlock) -> str:
        key = f"mermaid:{node.diagram_id}"
        if key in self.staged_assets:
            path = escape_typst_str(self.staged_assets[key])
            alt = escape_typst_str(
                _normalize_single_line(f"Diagram: {node.diagram_id or 'mermaid'}")
            )
            return f'#figure(\n  image("{path}", alt: "{alt}", width: 100%),\n)\n\n'
        if self.opts.allow_raw_mermaid:
            return self._emit_code_block(CodeBlock(lang="mermaid", text=node.raw, line=node.line))
        if self.opts.strict:
            raise ValueError(
                f"MermaidBlock {node.diagram_id!r} has no rendered SVG "
                "(set allow_raw_mermaid=True to embed raw source)"
            )
        label = escape_typst_markup(node.diagram_id or "mermaid")
        return (
            f"#block(width: 100%, fill: {self.surface_expr}, "
            f"stroke: 0.6pt + {self.border_expr}, inset: 8pt, radius: 3pt)["
            f"Mermaid diagram omitted: {label}"
            f"]\n\n"
        )

    def _emit_code_block(self, node: CodeBlock) -> str:
        escaped_code = escape_typst_str(node.text)
        lang_clean = node.lang.strip()
        if lang_clean:
            raw_call = f'#raw("{escaped_code}", block: true, lang: "{escape_typst_str(lang_clean)}")'
        else:
            raw_call = f'#raw("{escaped_code}", block: true)'
        return (
            f"#block(width: 100%, fill: {self.surface_expr}, "
            f"stroke: 0.5pt + {self.border_expr}, inset: 8pt, radius: 3pt, breakable: true)[\n"
            f"  {raw_call}\n"
            f"]\n\n"
        )

    def _emit_activity_box(self, node: ActivityBox) -> str:
        title = escape_typst_markup(node.title.strip() or "Activity")
        body = self._emit_blocks(node.blocks).strip()
        return (
            f"#block(width: 100%, fill: {self.surface_expr}, "
            f"stroke: 1pt + {self.accent_expr}, inset: (x: 10pt, y: 8pt), "
            f"radius: 4pt, breakable: true)[\n"
            f'  #text(weight: "bold", fill: {self.accent_expr})[{title}]\n\n'
            f"{body}\n"
            f"]\n\n"
        )

    def _emit_blocks(self, blocks: Sequence[BlockNode]) -> str:
        chunks: list[str] = []
        for block in blocks:
            if isinstance(block, Heading):
                chunks.append(self._emit_heading(block))
            elif isinstance(block, Para):
                chunks.append(f"{self._emit_inlines(block.inlines)}\n\n")
            elif isinstance(block, Alert):
                chunks.append(self._emit_alert(block))
            elif isinstance(block, ListBlock):
                chunks.append(self._emit_list(block))
            elif isinstance(block, Table):
                chunks.append(self._emit_table(block))
            elif isinstance(block, Figure):
                chunks.append(self._emit_figure(block))
            elif isinstance(block, MathBlock):
                typst_math, alt = _math_to_typst_and_alt(block)
                chunks.append(
                    f'#math.equation(block: true, alt: "{escape_typst_str(alt)}", $ {typst_math} $)\n\n'
                )
            elif isinstance(block, CodeBlock):
                chunks.append(self._emit_code_block(block))
            elif isinstance(block, MermaidBlock):
                chunks.append(self._emit_mermaid(block))
            elif isinstance(block, ThematicBreak):
                chunks.append(
                    f"#pdf.artifact[#line(length: 100%, stroke: 0.6pt + {self.border_expr})]\n\n"
                )
            elif isinstance(block, ActivityBox):
                chunks.append(self._emit_activity_box(block))
        return "".join(chunks)

    def emit_document(self, doc: Document) -> str:
        title = (
            self.opts.title_override.strip()
            or doc.title.strip()
            or str(doc.meta.get("title", "")).strip()
            or "Untitled Document"
        )
        author = self.opts.author_override.strip() or str(doc.meta.get("author", "")).strip()
        lang = self.opts.lang_override.strip() or str(doc.meta.get("lang", "")).strip() or "en"

        out = [self._emit_preamble(title, author, lang, is_booklet=False)]
        self.prev_heading_level = 0
        self.heading_offset = 0
        has_leading_h1 = (
            bool(doc.blocks)
            and isinstance(doc.blocks[0], Heading)
            and doc.blocks[0].level == 1
        )
        display_title = self.opts.title_override.strip() or doc.title.strip()
        if display_title and not has_leading_h1:
            out.append(f"= {escape_typst_markup(display_title)}\n\n")
            self.prev_heading_level = 1
        out.append(self._emit_blocks(doc.blocks))

        if doc.nav_footer:
            out.append(
                f"#pdf.artifact[#line(length: 100%, stroke: 0.5pt + {self.border_expr})]\n\n"
            )
            nav_items = [self._emit_inlines((lnk,)) for lnk in doc.nav_footer]
            out.append(" | ".join(nav_items) + "\n")
        return "".join(out)

    def emit_booklet(self, booklet: Booklet) -> str:
        title = (
            self.opts.title_override.strip()
            or booklet.title.strip()
            or str(booklet.meta.get("title", "")).strip()
            or "Untitled Document"
        )
        subtitle = self.opts.subtitle_override.strip() or booklet.subtitle.strip()
        author = self.opts.author_override.strip() or str(booklet.meta.get("author", "")).strip()
        lang = self.opts.lang_override.strip() or str(booklet.meta.get("lang", "")).strip() or "en"

        out = [self._emit_preamble(title, author, lang, is_booklet=True)]
        # Cover page: styled #text(...) (NOT heading `=`) so PDF/UA-1 keeps H1 structure clean.
        out.append(
            "#v(2.5cm)\n"
            f"#pdf.artifact[#block(width: 56pt, height: 4pt, fill: {self.accent_expr}, radius: 2pt)[]]\n"
            "#v(0.8cm)\n"
            f'#text(size: {_fmt_num(self.typo.h1_pt * 1.45)}pt, weight: "bold", '
            f'fill: {self.head_fg_expr})[{escape_typst_markup(title)}]\n\n'
        )
        if subtitle:
            out.append(
                f'#text(size: {_fmt_num(self.typo.h2_pt)}pt, fill: {self.muted_expr})'
                f"[{escape_typst_markup(subtitle)}]\n\n"
            )
        if booklet.intro_note.strip():
            out.append(
                f"#v(1cm)\n#block(width: 100%, stroke: (left: 2pt + {self.border_expr}), "
                f"inset: (left: 10pt, y: 4pt))[{escape_typst_markup(booklet.intro_note.strip())}]\n\n"
            )
        if author:
            out.append(f'#v(1fr)\n#text(size: 10pt, fill: {self.muted_expr})[{escape_typst_markup(author)}]\n')
        out.append("\n#pagebreak()\n\n")

        # TOC stays at level 1 for PDF/UA-1.
        out.append("= Table of Contents\n\n")
        out.append("#outline(title: none, depth: 3)\n\n")

        for chapter in booklet.chapters:
            out.append("#pagebreak(weak: true)\n\n")
            chap_title = chapter.title.strip() or "Chapter"
            out.append(f"= {escape_typst_markup(chap_title)}\n\n")
            self.prev_heading_level = 1
            self.heading_offset = 1

            blocks = chapter.blocks
            if (
                blocks
                and isinstance(blocks[0], Heading)
                and blocks[0].level == 1
                and blocks[0].raw_text.strip().lower() == chap_title.lower()
            ):
                blocks = blocks[1:]
            out.append(self._emit_blocks(blocks))

        return "".join(out)


def emit_typst(
    target: Document | Booklet,
    preset: Preset,
    opts: RenderOptions,
    *,
    staged_assets: dict[str, str] | None = None,
    alerts: Sequence[CalloutSpec] = (),
) -> str:
    """Emit safe, PDF/UA-1-compatible Typst source for a Document or Booklet IR."""
    typo = resolve_typography(
        preset,
        medium=opts.medium,
        density=opts.density,
        large_print=opts.large_print,
    )
    emitter = _TypstEmitter(preset, opts, typo, staged_assets=staged_assets, alerts=alerts)
    if isinstance(target, Booklet):
        return emitter.emit_booklet(target)
    return emitter.emit_document(target)


def _iter_inlines_assets(
    inlines: Sequence[InlineNode],
    doc_source: Path | None,
) -> list[tuple[str, Path | None]]:
    found: list[tuple[str, Path | None]] = []
    for node in inlines:
        if isinstance(node, ImageInline):
            found.append((node.src, doc_source))
        elif isinstance(node, (Strong, Emph, Link)):
            found.extend(_iter_inlines_assets(node.inlines, doc_source))
    return found


def _iter_block_assets(
    blocks: Sequence[BlockNode],
    doc_source: Path | None,
) -> tuple[list[tuple[str, Path | None]], list[MermaidBlock]]:
    images: list[tuple[str, Path | None]] = []
    mermaids: list[MermaidBlock] = []
    for block in blocks:
        if isinstance(block, Figure):
            images.append((block.src, doc_source))
            images.extend(_iter_inlines_assets(block.caption_inlines, doc_source))
        elif isinstance(block, (Para, Heading)):
            images.extend(_iter_inlines_assets(block.inlines, doc_source))
        elif isinstance(block, Alert):
            images.extend(_iter_inlines_assets(block.title_inlines, doc_source))
            sub_img, sub_mmd = _iter_block_assets(block.blocks, doc_source)
            images.extend(sub_img)
            mermaids.extend(sub_mmd)
        elif isinstance(block, ListBlock):
            for item in block.items:
                sub_img, sub_mmd = _iter_block_assets(item.blocks, doc_source)
                images.extend(sub_img)
                mermaids.extend(sub_mmd)
        elif isinstance(block, Table):
            for cell in block.headers:
                images.extend(_iter_inlines_assets(cell, doc_source))
            for row in block.rows:
                for cell in row:
                    images.extend(_iter_inlines_assets(cell, doc_source))
        elif isinstance(block, ActivityBox):
            sub_img, sub_mmd = _iter_block_assets(block.blocks, doc_source)
            images.extend(sub_img)
            mermaids.extend(sub_mmd)
        elif isinstance(block, MermaidBlock):
            mermaids.append(block)
    return images, mermaids


def _assert_no_symlinks_under(candidate: Path, stop_at: Path) -> None:
    cur = candidate
    stop_resolved = stop_at.resolve()
    while True:
        if cur.is_symlink():
            raise ValueError(f"Symlink asset paths are forbidden in Typst staging: {cur}")
        if cur == stop_at:
            break
        try:
            if cur.resolve() == stop_resolved:
                break
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _stage_assets(
    target: Document | Booklet,
    stage_dir: Path,
    project_root: Path | None,
) -> dict[str, str]:
    assets_dir = stage_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(assets_dir, 0o700)

    if isinstance(target, Booklet):
        all_images: list[tuple[str, Path | None]] = []
        all_mermaids: list[MermaidBlock] = []
        for chap in target.chapters:
            imgs, mmds = _iter_block_assets(chap.blocks, chap.source_path)
            all_images.extend(imgs)
            all_mermaids.extend(mmds)
    else:
        all_images, all_mermaids = _iter_block_assets(target.blocks, target.source_path)

    staged: dict[str, str] = {}
    resolved_to_rel: dict[Path, str] = {}
    idx = 0
    root_resolved = project_root.resolve() if project_root is not None else None

    for raw_src, doc_source in all_images:
        if raw_src in staged:
            continue
        if not raw_src or "\x00" in raw_src:
            raise ValueError(f"Invalid image asset path: {raw_src!r}")
        parsed = urlparse(raw_src)
        if parsed.scheme:
            raise ValueError(f"External or scheme URLs are forbidden in Typst staging: {raw_src!r}")

        src_path = Path(raw_src)
        if src_path.is_absolute():
            candidate = src_path
            base_dir = root_resolved or src_path.parent
        else:
            if doc_source is not None:
                base_dir = doc_source.parent
            elif project_root is not None:
                base_dir = project_root
            else:
                base_dir = Path.cwd()
            candidate = base_dir / src_path

        if candidate.is_symlink():
            raise ValueError(f"Symlink asset paths are forbidden in Typst staging: {raw_src!r}")
        if root_resolved is not None:
            _assert_no_symlinks_under(candidate, project_root)  # type: ignore[arg-type]
        elif not src_path.is_absolute():
            _assert_no_symlinks_under(candidate, base_dir)

        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Image asset not found: {raw_src!r}") from exc

        if root_resolved is not None:
            if not resolved.is_relative_to(root_resolved):
                raise ValueError(
                    f"Image asset escapes project_root ({root_resolved}): {raw_src!r}"
                )
        else:
            if not src_path.is_absolute() and not resolved.is_relative_to(base_dir.resolve()):
                raise ValueError(f"Image asset escapes document directory: {raw_src!r}")

        if not resolved.is_file():
            raise ValueError(f"Image asset is not a regular file: {raw_src!r}")

        ext = resolved.suffix.lower()
        if ext not in _ALLOWED_ASSET_EXTS:
            raise ValueError(
                f"Unsupported image extension {ext!r} for {raw_src!r} "
                f"(allowed: {sorted(_ALLOWED_ASSET_EXTS)})"
            )

        if resolved in resolved_to_rel:
            staged[raw_src] = resolved_to_rel[resolved]
            continue

        idx += 1
        rel = f"assets/{idx:04d}{ext}"
        dest = stage_dir / rel
        if ext == ".svg":
            safe_bytes = sanitize_svg(resolved.read_bytes())
            dest.write_bytes(safe_bytes)
        else:
            shutil.copyfile(resolved, dest)
        resolved_to_rel[resolved] = rel
        staged[raw_src] = rel

    for block in all_mermaids:
        if block.svg_bytes is None:
            continue
        key = f"mermaid:{block.diagram_id}"
        if key in staged:
            continue
        safe_bytes = sanitize_svg(block.svg_bytes)
        idx += 1
        rel = f"assets/{idx:04d}.svg"
        (stage_dir / rel).write_bytes(safe_bytes)
        staged[key] = rel

    return staged


def _discover_fonts_dir() -> Path:
    try:
        res = resources.files("hyperfocused.assets").joinpath("fonts")
        candidate = Path(str(res))
        if candidate.is_dir():
            return candidate
    except ModuleNotFoundError:
        pass
    fallback = Path(__file__).resolve().parents[1] / "assets" / "fonts"
    if fallback.is_dir():
        return fallback
    raise RuntimeError("Vendored Atkinson fonts directory not found")


def _count_pdf_pages(pdf_path: Path) -> int:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError:
        return 0
    try:
        return len(PdfReader(str(pdf_path)).pages)
    except Exception:  # noqa: BLE001
        return 0


def _discover_typst_bin() -> tuple[str | None, str]:
    env_bin = os.environ.get("TYPST_BIN", "").strip()
    if env_bin:
        candidate = Path(env_bin)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate), ""
        return None, f"TYPST_BIN is set to non-executable or missing path: {env_bin!r}"
    found = shutil.which("typst")
    if found:
        return found, ""
    return None, "typst binary not found on PATH (and TYPST_BIN is unset)"


class TypstBackend:
    """Sandboxed Typst CLI backend implementing RenderBackend."""

    name: str = "typst"

    def __init__(self, *, alerts: Sequence[CalloutSpec] = ()) -> None:
        self._alerts: tuple[CalloutSpec, ...] = tuple(alerts)

    def is_available(self) -> tuple[bool, str]:
        typst_bin, err = _discover_typst_bin()
        if typst_bin is None:
            return False, err
        try:
            proc = subprocess.run(
                [typst_bin, "--version"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"Failed to execute typst ({typst_bin}): {exc}"
        if proc.returncode != 0:
            return False, f"typst --version failed (rc={proc.returncode}): {proc.stderr.strip()}"
        output = (proc.stdout or proc.stderr).strip()
        match = _VERSION_RE.search(output)
        if not match:
            return False, f"Unable to parse typst version from {output!r}"
        ver = tuple(int(part) for part in match.groups())
        if ver < MIN_TYPST_VERSION:
            min_str = ".".join(str(x) for x in MIN_TYPST_VERSION)
            got_str = ".".join(str(x) for x in ver)
            return False, f"typst {got_str} is older than required minimum {min_str}"
        return True, output

    def render(
        self,
        target: Document | Booklet,
        preset: Preset,
        out_path: Path,
        opts: RenderOptions,
    ) -> RenderResult:
        pdf_std = validate_pdf_standard(opts.pdf_standard, "typst")
        ok, info = self.is_available()
        if not ok:
            raise RuntimeError(f"Typst backend unavailable: {info}")
        typst_bin, _ = _discover_typst_bin()
        assert typst_bin is not None

        fonts_dir = _discover_fonts_dir()
        out_pdf = Path(out_path)
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        resolved_out = out_pdf.resolve()

        with tempfile.TemporaryDirectory(prefix="hf-typst-") as tmp_root:
            stage_dir = Path(tmp_root)
            os.chmod(stage_dir, 0o700)

            staged_assets = _stage_assets(target, stage_dir, opts.project_root)
            typ_source = emit_typst(
                target,
                preset,
                opts,
                staged_assets=staged_assets,
                alerts=self._alerts or preset.callouts,
            )
            doc_typ = stage_dir / "doc.typ"
            doc_typ.write_text(typ_source, encoding="utf-8")

            cmd = [
                typst_bin,
                "compile",
                "--font-path",
                str(fonts_dir),
                "--ignore-system-fonts",
            ]
            if pdf_std:
                cmd.extend(["--pdf-standard", pdf_std])
            cmd.extend(
                [
                    "--root",
                    str(stage_dir),
                    "--",
                    str(doc_typ),
                    str(resolved_out),
                ]
            )

            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=DEFAULT_COMPILE_TIMEOUT_S,
                check=False,
            )

        if proc.returncode != 0:
            raise RuntimeError(
                f"typst compile failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )

        pages = _count_pdf_pages(resolved_out)
        warnings: list[str] = []
        if proc.stderr.strip():
            warnings.extend(line for line in proc.stderr.splitlines() if line.strip())

        return RenderResult(
            out_path=resolved_out,
            engine="typst",
            pages=pages,
            pdf_standard=pdf_std,
            stderr=proc.stderr,
            warnings=warnings,
        )
