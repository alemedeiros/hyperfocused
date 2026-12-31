"""IR-based and raw-text document linter for hyperfocused (`HF-L0xx` rules)."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from hyperfocused.manifest import ManifestError, find_manifest, load_manifest
from hyperfocused.models import (
    AuditReport,
    DocumentSlot,
    EditionSpec,
    ExitCode,
    Finding,
    ProjectManifest,
    Severity,
)
from hyperfocused.parse.ir import (
    ActivityBox,
    Alert,
    BlockNode,
    CodeBlock,
    CodeSpan,
    Document,
    Emph,
    Figure,
    Heading,
    ImageInline,
    InlineNode,
    LineBreak,
    Link,
    ListBlock,
    MathBlock,
    MathInline,
    MermaidBlock,
    Para,
    Strong,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.parse.mermaid import MermaidResolutionError
from hyperfocused.presets.schema import Preset, PresetError, load_preset
from hyperfocused.qa.pii import ADVISORY_PII_RULES, scan_pii

_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([^\s`]*)")
_TABLE_SEP_RE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$")
_HEADING_RAW_RE = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_AUDIT_TOKEN_RE = re.compile(r"\b(?:DEAD_LINK|UNVERIFIED_BLOCKED)\b")
_LINE_ANCHOR_RE = re.compile(r"^L(\d+)(?:-L?(\d+))?$")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_RAW_LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_SENTENCE_SPLIT_RE = re.compile(r"[.!?]+(?:\s+|$)")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_REGEX_META_RE = re.compile(r"[\\^$|()\[\]+?]|(?:\.\*|\.\+)")

_SPATIAL_COLOR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bas shown (?:on the )?(?:left|right|above|below)\b", re.IGNORECASE),
    re.compile(
        r"\bin the (?:red|green|blue|yellow|orange|purple|grey|gray) "
        r"(?:box|column|row|panel|cell|bar|line|section|area|corner|chart)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:the )?(?:red|green|blue|yellow|orange|purple) "
        r"(?:box|column|button|indicator|badge|line|bar|text|arrow)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:on|to) the (?:left|right) (?:side|column|panel|margin)\b", re.IGNORECASE),
    re.compile(r"\bsee (?:above|below)\b", re.IGNORECASE),
)

_KIDS_HAZARD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("mains", re.compile(r"\bmains\b", re.IGNORECASE)),
    ("110V", re.compile(r"\b110\s*v\b", re.IGNORECASE)),
    ("120V", re.compile(r"\b120\s*v\b", re.IGNORECASE)),
    ("220V", re.compile(r"\b220\s*v\b", re.IGNORECASE)),
    ("240V", re.compile(r"\b240\s*v\b", re.IGNORECASE)),
    ("wall outlet", re.compile(r"\bwall\s+outlets?\b", re.IGNORECASE)),
    ("solder", re.compile(r"\bsolder(?:ing|ed)?\b", re.IGNORECASE)),
    ("scalpel", re.compile(r"\bscalpels?\b", re.IGNORECASE)),
    ("utility knife", re.compile(r"\butility\s+kni(?:fe|ves)\b", re.IGNORECASE)),
    ("acid", re.compile(r"\bacids?\b", re.IGNORECASE)),
    ("bleach", re.compile(r"\bbleach\b", re.IGNORECASE)),
    ("lithium-ion puncture", re.compile(r"\blithium[- ]ion\s+punctures?\b", re.IGNORECASE)),
    ("open flame", re.compile(r"\bopen\s+flames?\b", re.IGNORECASE)),
)


def _inlines_text(inlines: Sequence[InlineNode], *, include_code: bool = True) -> str:
    parts: list[str] = []
    for node in inlines:
        if isinstance(node, Text):
            parts.append(node.text)
        elif isinstance(node, (Strong, Emph, Link)):
            parts.append(_inlines_text(node.inlines, include_code=include_code))
        elif isinstance(node, CodeSpan):
            if include_code:
                parts.append(node.text)
        elif isinstance(node, ImageInline):
            parts.append(node.alt)
        elif isinstance(node, MathInline):
            if include_code:
                parts.append(node.raw)
        elif isinstance(node, LineBreak):
            parts.append("\n" if not node.soft else " ")
    return "".join(parts)


def _walk_inlines(inlines: Sequence[InlineNode]) -> Iterable[InlineNode]:
    for node in inlines:
        yield node
        if isinstance(node, (Strong, Emph, Link)):
            yield from _walk_inlines(node.inlines)


def _walk_blocks(blocks: Sequence[BlockNode]) -> Iterable[BlockNode]:
    for block in blocks:
        yield block
        if isinstance(block, (Alert, ActivityBox)):
            yield from _walk_blocks(block.blocks)
        elif isinstance(block, ListBlock):
            for item in block.items:
                yield from _walk_blocks(item.blocks)


def _block_inlines(block: BlockNode) -> Iterable[tuple[InlineNode, int]]:
    if isinstance(block, (Heading, Para)):
        for n in _walk_inlines(block.inlines):
            yield n, block.line
    elif isinstance(block, Alert):
        for n in _walk_inlines(block.title_inlines):
            yield n, block.line
    elif isinstance(block, Table):
        for cell in block.headers:
            for n in _walk_inlines(cell):
                yield n, block.line
        for row in block.rows:
            for cell in row:
                for n in _walk_inlines(cell):
                    yield n, block.line
    elif isinstance(block, Figure):
        for n in _walk_inlines(block.caption_inlines):
            yield n, block.line


def _count_words(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _strip_inline_code(line: str) -> str:
    """Replace inline backtick code spans with spaces to preserve line checks."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if line[i] == "\\":
            out.append(line[i : i + 2])
            i += 2
            continue
        if line[i] == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            ticks = j - i
            close = line.find("`" * ticks, j)
            if close != -1:
                out.append(" " * (close + ticks - i))
                i = close + ticks
                continue
        out.append(line[i])
        i += 1
    return "".join(out)


def _split_gfm_row(line: str) -> list[str]:
    """Split a GFM table row into cells, ignoring escaped pipes and code spans."""
    cleaned = _strip_inline_code(line).strip()
    cleaned = cleaned.removeprefix("|")
    if cleaned.endswith("|") and not cleaned.endswith("\\|"):
        cleaned = cleaned[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(cleaned):
        ch = cleaned[i]
        if ch == "\\" and i + 1 < len(cleaned):
            buf.append(cleaned[i : i + 2])
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf))
    return cells


def _iter_non_code_lines(raw_text: str) -> Iterable[tuple[int, str, bool]]:
    """Yield (line_no, line_text, in_code_fence)."""
    fence_char = ""
    fence_len = 0
    for idx, line in enumerate(raw_text.splitlines(), start=1):
        if fence_char:
            close_m = re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line)
            yield idx, line, True
            if close_m:
                fence_char = ""
                fence_len = 0
            continue
        open_m = _FENCE_OPEN_RE.match(line)
        if open_m:
            marker = open_m.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            yield idx, line, True
            continue
        yield idx, line, False


def _check_gfm_tables(raw_text: str, path_label: str) -> list[Finding]:
    """HF-L001: GFM table integrity (doubled `||`, mismatched column counts)."""
    findings: list[Finding] = []
    lines = list(_iter_non_code_lines(raw_text))
    i = 0
    total = len(lines)
    while i < total:
        line_no, line, in_code = lines[i]
        if in_code:
            i += 1
            continue
        if (
            i + 1 < total
            and not lines[i + 1][2]
            and "|" in line
            and _TABLE_SEP_RE.match(lines[i + 1][1])
        ):
            header_cells = _split_gfm_row(line)
            sep_cells = _split_gfm_row(lines[i + 1][1])
            expected_cols = len(header_cells)
            if "||" in _strip_inline_code(line):
                findings.append(
                    Finding(
                        rule_id="HF-L001",
                        severity=Severity.ERROR,
                        message="Table header contains empty doubled pipe '||' delimiter.",
                        path=path_label,
                        line=line_no,
                        context=line.strip()[:120],
                    )
                )
            if len(sep_cells) != expected_cols:
                findings.append(
                    Finding(
                        rule_id="HF-L001",
                        severity=Severity.ERROR,
                        message=(
                            f"Table separator has {len(sep_cells)} columns, "
                            f"expected {expected_cols}."
                        ),
                        path=path_label,
                        line=lines[i + 1][0],
                        context=lines[i + 1][1].strip()[:120],
                    )
                )
            j = i + 2
            while j < total and not lines[j][2]:
                r_no, r_line, _ = lines[j]
                if not r_line.strip() or "|" not in r_line:
                    break
                if "||" in _strip_inline_code(r_line):
                    findings.append(
                        Finding(
                            rule_id="HF-L001",
                            severity=Severity.ERROR,
                            message="Table row contains empty doubled pipe '||' delimiter.",
                            path=path_label,
                            line=r_no,
                            context=r_line.strip()[:120],
                        )
                    )
                row_cells = _split_gfm_row(r_line)
                if len(row_cells) != expected_cols:
                    findings.append(
                        Finding(
                            rule_id="HF-L001",
                            severity=Severity.ERROR,
                            message=(
                                f"Table row has {len(row_cells)} columns, "
                                f"expected {expected_cols}."
                            ),
                            path=path_label,
                            line=r_no,
                            context=r_line.strip()[:120],
                        )
                    )
                j += 1
            i = j
            continue
        i += 1
    return findings


def _check_balanced_dollars(raw_text: str, path_label: str) -> list[Finding]:
    """HF-L002: Unbalanced unescaped `$` or `$$` outside code spans/blocks."""
    findings: list[Finding] = []
    double_open_line = 0
    single_open_line = 0
    for line_no, line, in_code in _iter_non_code_lines(raw_text):
        if in_code:
            continue
        cleaned = _strip_inline_code(line)
        i = 0
        n = len(cleaned)
        while i < n:
            ch = cleaned[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "$":
                if i + 1 < n and cleaned[i + 1] == "$":
                    if double_open_line == 0:
                        double_open_line = line_no
                    else:
                        double_open_line = 0
                    i += 2
                    continue
                if double_open_line == 0:
                    if single_open_line == 0:
                        single_open_line = line_no
                    else:
                        single_open_line = 0
                i += 1
                continue
            i += 1
    if double_open_line:
        findings.append(
            Finding(
                rule_id="HF-L002",
                severity=Severity.ERROR,
                message="Unbalanced display math '$$' delimiter outside code blocks.",
                path=path_label,
                line=double_open_line,
            )
        )
    if single_open_line:
        findings.append(
            Finding(
                rule_id="HF-L002",
                severity=Severity.ERROR,
                message="Unbalanced unescaped '$' delimiter outside code spans/blocks.",
                path=path_label,
                line=single_open_line,
            )
        )
    return findings


def _url_matches_banned(url: str, pattern: str) -> bool:
    if pattern.startswith("re:"):
        try:
            return re.search(pattern[3:], url) is not None
        except re.error:
            return False
    if pattern in url:
        return True
    if _REGEX_META_RE.search(pattern):
        try:
            return re.search(pattern, url) is not None
        except re.error:
            return False
    return False


def _collect_doc_targets(doc: Document) -> tuple[list[tuple[str, int, str]], list[tuple[str, int, str]]]:
    """Return (links, images) as lists of (target, line, kind)."""
    links: list[tuple[str, int, str]] = []
    images: list[tuple[str, int, str]] = []
    for block in _walk_blocks(doc.blocks):
        if isinstance(block, Figure):
            images.append((block.src, block.line, "figure"))
        for node, line in _block_inlines(block):
            if isinstance(node, Link):
                links.append((node.href, line, "link"))
            elif isinstance(node, ImageInline):
                images.append((node.src, line, "image"))
    for nav_link in doc.nav_footer:
        links.append((nav_link.href, 0, "nav_footer"))
    return links, images


def _check_link_target(
    target: str,
    line: int,
    kind: str,
    *,
    base_dir: Path | None,
    raw_text: str | None,
    path_label: str,
) -> list[Finding]:
    """HF-L005: Reject file:// hrefs, broken relative links/images, invalid #Lstart-Lend."""
    findings: list[Finding] = []
    stripped = target.strip()
    if not stripped:
        return findings

    lower = stripped.lower()
    if lower.startswith("file:"):
        findings.append(
            Finding(
                rule_id="HF-L005",
                severity=Severity.ERROR,
                message=f"Forbidden file:// URI in {kind}.",
                path=path_label,
                line=line,
                context=stripped[:120],
            )
        )
        return findings

    if lower.startswith(("http://", "https://", "mailto:", "tel:", "data:", "javascript:")):
        return findings

    parsed = urlsplit(stripped)
    if parsed.scheme and _URL_SCHEME_RE.match(stripped):
        return findings

    rel_part = unquote(parsed.path)
    fragment = unquote(parsed.fragment)

    target_file: Path | None = None
    if rel_part:
        if base_dir is not None:
            candidate = (base_dir / rel_part).resolve()
            if not candidate.exists():
                findings.append(
                    Finding(
                        rule_id="HF-L005",
                        severity=Severity.ERROR,
                        message=f"Broken relative {kind} target: {rel_part!r}.",
                        path=path_label,
                        line=line,
                        context=stripped[:120],
                    )
                )
                return findings
            if candidate.is_file():
                target_file = candidate
    elif fragment and raw_text is not None:
        anchor_m = _LINE_ANCHOR_RE.match(fragment)
        if anchor_m:
            total_lines = len(raw_text.splitlines())
            start = int(anchor_m.group(1))
            end = int(anchor_m.group(2)) if anchor_m.group(2) else start
            if start < 1 or end < start or end > total_lines:
                findings.append(
                    Finding(
                        rule_id="HF-L005",
                        severity=Severity.ERROR,
                        message=(
                            f"Invalid line anchor '#{fragment}' (document has {total_lines} lines)."
                        ),
                        path=path_label,
                        line=line,
                        context=stripped[:120],
                    )
                )
        return findings

    if target_file is not None and fragment:
        anchor_m = _LINE_ANCHOR_RE.match(fragment)
        if anchor_m:
            try:
                total_lines = len(target_file.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                return findings
            start = int(anchor_m.group(1))
            end = int(anchor_m.group(2)) if anchor_m.group(2) else start
            if start < 1 or end < start or end > total_lines:
                findings.append(
                    Finding(
                        rule_id="HF-L005",
                        severity=Severity.ERROR,
                        message=(
                            f"Invalid line anchor '#{fragment}' for {rel_part!r} "
                            f"(target has {total_lines} lines)."
                        ),
                        path=path_label,
                        line=line,
                        context=stripped[:120],
                    )
                )
    return findings


def _flatten_doc_text(doc: Document, *, include_code: bool = True, include_meta: bool = False) -> str:
    chunks: list[str] = []
    if include_meta and doc.title:
        chunks.append(doc.title)
    if include_meta:
        for k, v in doc.meta.items():
            if isinstance(v, str):
                chunks.append(f"{k}: {v}")
            elif isinstance(v, list):
                chunks.extend(str(item) for item in v if isinstance(item, str))
    for block in _walk_blocks(doc.blocks):
        if isinstance(block, Heading):
            chunks.append(block.raw_text or _inlines_text(block.inlines, include_code=include_code))
        elif isinstance(block, Para):
            chunks.append(_inlines_text(block.inlines, include_code=include_code))
        elif isinstance(block, Alert):
            chunks.append(_inlines_text(block.title_inlines, include_code=include_code))
        elif isinstance(block, Table):
            for cell in block.headers:
                chunks.append(_inlines_text(cell, include_code=include_code))
            for row in block.rows:
                for cell in row:
                    chunks.append(_inlines_text(cell, include_code=include_code))
        elif isinstance(block, Figure):
            chunks.append(block.alt)
            chunks.append(_inlines_text(block.caption_inlines, include_code=include_code))
        elif isinstance(block, CodeBlock) and include_code:
            chunks.append(block.text)
        elif isinstance(block, (MathBlock, MermaidBlock)) and include_code:
            chunks.append(block.raw)
        elif isinstance(block, ActivityBox):
            chunks.append(block.title)
    return "\n".join(c for c in chunks if c)


def _flatten_blocks_text(blocks: Sequence[BlockNode]) -> str:
    parts: list[str] = []
    for block in _walk_blocks(blocks):
        if isinstance(block, Heading):
            parts.append(block.raw_text or _inlines_text(block.inlines))
        elif isinstance(block, Para):
            parts.append(_inlines_text(block.inlines))
        elif isinstance(block, Alert):
            parts.append(_inlines_text(block.title_inlines))
        elif isinstance(block, Table):
            for cell in block.headers:
                parts.append(_inlines_text(cell))
            for row in block.rows:
                for cell in row:
                    parts.append(_inlines_text(cell))
        elif isinstance(block, Figure):
            parts.append(block.alt)
            parts.append(_inlines_text(block.caption_inlines))
        elif isinstance(block, CodeBlock):
            parts.append(block.text)
        elif isinstance(block, ActivityBox):
            parts.append(block.title)
    return "\n".join(parts)


def _redact_pii_context(rule_id: str, matched: str) -> str:
    if rule_id == "HF-PII-TOKEN":
        return f"{rule_id}: {matched[:6]}...<redacted>"
    return f"{rule_id}: {matched[:80]}"


def _is_ua1_typst(resolved_engine: str, resolved_pdf_standard: str) -> bool:
    eng = resolved_engine.strip().lower()
    std = resolved_pdf_standard.strip().lower()
    return eng == "typst" and std in {"ua-1", "pdf/ua-1", "pdfua-1"}


def _check_headings(
    doc: Document,
    *,
    enforce: bool,
    path_label: str,
) -> list[Finding]:
    """HF-L008: Headings must start at H1 and never skip levels."""
    if not enforce:
        return []
    headings = [b for b in _walk_blocks(doc.blocks) if isinstance(b, Heading)]
    if not headings:
        return []
    findings: list[Finding] = []
    # build_document() pops a leading `# H1` into doc.title, leaving H2+ as headings[0].
    prev = 1 if (doc.title.strip() and headings[0].level != 1) else 0
    for h in headings:
        if prev == 0 and h.level != 1:
            findings.append(
                Finding(
                    rule_id="HF-L008",
                    severity=Severity.ERROR,
                    message=f"Document headings must start at H1, found H{h.level}.",
                    path=path_label,
                    line=h.line,
                    context=h.raw_text[:80],
                )
            )
        elif prev > 0 and h.level > prev + 1:
            findings.append(
                Finding(
                    rule_id="HF-L008",
                    severity=Severity.ERROR,
                    message=f"Skipped heading level: H{prev} -> H{h.level}.",
                    path=path_label,
                    line=h.line,
                    context=h.raw_text[:80],
                )
            )
        prev = h.level
    return findings


def _check_atvd(doc: Document, full_text: str, path_label: str) -> list[Finding]:
    """HF-L010: Require Audio-Tactile Visual Description and Overview/Values/Presentation."""
    del doc
    findings: list[Finding] = []
    lower_text = full_text.lower()
    marker = "audio-tactile visual description"
    idx = lower_text.find(marker)
    if idx == -1:
        findings.append(
            Finding(
                rule_id="HF-L010",
                severity=Severity.ERROR,
                message="Missing required 'Audio-Tactile Visual Description' section/marker.",
                path=path_label,
            )
        )
        return findings
    atvd_region = lower_text[idx + len(marker) :]
    missing: list[str] = []
    for sub in ("overview", "values", "presentation"):
        if not re.search(rf"\b{sub}\b", atvd_region):
            missing.append(sub.capitalize())
    if missing:
        findings.append(
            Finding(
                rule_id="HF-L010",
                severity=Severity.ERROR,
                message=(
                    "Audio-Tactile Visual Description is missing required sub-marker(s): "
                    + ", ".join(missing)
                    + "."
                ),
                path=path_label,
            )
        )
    return findings


def _check_kpis_and_matrix(doc: Document, preset: Preset, path_label: str) -> list[Finding]:
    """HF-L027: executive-brief max_kpis / max_matrix_dim advisory checks."""
    findings: list[Finding] = []
    max_kpis = preset.editorial.max_kpis
    max_matrix_dim = preset.editorial.max_matrix_dim

    if max_kpis is not None:
        kpi_count = 0
        in_kpi_section = False
        kpi_heading_level = 0
        for block in doc.blocks:
            if isinstance(block, Heading):
                ht = block.raw_text.lower()
                if "kpi" in ht or "key metric" in ht:
                    in_kpi_section = True
                    kpi_heading_level = block.level
                elif in_kpi_section and block.level <= kpi_heading_level:
                    in_kpi_section = False
            elif isinstance(block, Table):
                header_joined = " ".join(_inlines_text(c).lower() for c in block.headers)
                if "kpi" in header_joined or "metric" in header_joined or in_kpi_section:
                    kpi_count += len(block.rows)
            elif isinstance(block, ListBlock) and in_kpi_section:
                kpi_count += len(block.items)
            elif isinstance(block, Alert):
                title_text = _inlines_text(block.title_inlines).lower()
                if "kpi" in title_text or block.kind.upper() == "KPI":
                    kpi_count += 1
        if kpi_count > max_kpis:
            findings.append(
                Finding(
                    rule_id="HF-L027",
                    severity=Severity.WARNING,
                    message=f"KPI count ({kpi_count}) exceeds advisory max_kpis ({max_kpis}).",
                    path=path_label,
                )
            )

    if max_matrix_dim is not None:
        for block in _walk_blocks(doc.blocks):
            if not isinstance(block, Table):
                continue
            cols = max([len(block.headers)] + [len(r) for r in block.rows], default=0)
            rows = len(block.rows)
            if rows >= 2 and cols >= 2 and (cols > max_matrix_dim or rows > max_matrix_dim):
                findings.append(
                    Finding(
                        rule_id="HF-L027",
                        severity=Severity.WARNING,
                        message=(
                            f"Matrix/table dimensions ({rows}x{cols}) exceed advisory "
                            f"max_matrix_dim ({max_matrix_dim})."
                        ),
                        path=path_label,
                        line=block.line,
                    )
                )
    return findings


def _run_vale_check(
    file_path: Path,
    vale_config: Path,
    *,
    strict_external: bool,
    path_label: str,
) -> tuple[list[Finding], bool]:
    """HF-L028: Optional vale integration."""
    findings: list[Finding] = []
    vale_bin = shutil.which("vale")
    if vale_bin is None:
        sev = Severity.ERROR if strict_external else Severity.INFO
        findings.append(
            Finding(
                rule_id="HF-L028",
                severity=sev,
                message="Optional tool 'vale' not found on PATH.",
                path=path_label,
            )
        )
        return findings, strict_external
    try:
        proc = subprocess.run(
            [vale_bin, "--config", str(vale_config), "--output=JSON", str(file_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        sev = Severity.ERROR if strict_external else Severity.WARNING
        findings.append(
            Finding(
                rule_id="HF-L028",
                severity=sev,
                message=f"vale execution failed: {exc}",
                path=path_label,
            )
        )
        return findings, strict_external

    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {}
        if isinstance(payload, dict):
            for alerts in payload.values():
                if not isinstance(alerts, list):
                    continue
                for item in alerts:
                    if not isinstance(item, dict):
                        continue
                    findings.append(
                        Finding(
                            rule_id="HF-L028",
                            severity=Severity.WARNING,
                            message=f"vale ({item.get('Check', '')}): {item.get('Message', '')}",
                            path=path_label,
                            line=int(item.get("Line", 0) or 0),
                        )
                    )
    if proc.returncode not in (0, 1) and strict_external:
        return findings, True
    return findings, False


def _minimal_doc_from_raw(text: str, source_path: Path | None = None) -> Document:
    """Fallback stdlib IR builder used when parse.markdown is unavailable."""
    blocks: list[BlockNode] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line_no = i + 1
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        open_m = _FENCE_OPEN_RE.match(line)
        if open_m:
            marker = open_m.group(1)
            lang = open_m.group(2).strip().lower()
            fence_char = marker[0]
            fence_len = len(marker)
            body: list[str] = []
            j = i + 1
            while j < len(lines):
                if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", lines[j]):
                    j += 1
                    break
                body.append(lines[j])
                j += 1
            if lang == "mermaid":
                blocks.append(MermaidBlock(diagram_id="", raw="\n".join(body), svg_bytes=None, line=line_no))
            else:
                blocks.append(CodeBlock(lang=lang, text="\n".join(body), line=line_no))
            i = j
            continue
        h_m = _HEADING_RAW_RE.match(line)
        if h_m:
            level = len(h_m.group(1))
            raw_h = h_m.group(2).strip()
            blocks.append(
                Heading(level=level, inlines=(Text(raw_h),), raw_text=raw_h, line=line_no)
            )
            i += 1
            continue
        if (
            i + 1 < len(lines)
            and "|" in line
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            headers = tuple((Text(c.strip()),) for c in _split_gfm_row(line))
            rows: list[tuple[tuple[InlineNode, ...], ...]] = []
            j = i + 2
            while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                rows.append(tuple((Text(c.strip()),) for c in _split_gfm_row(lines[j])))
                j += 1
            blocks.append(
                Table(
                    headers=headers,
                    alignments=tuple("left" for _ in headers),
                    rows=tuple(rows),
                    line=line_no,
                )
            )
            i = j
            continue
        inlines: list[InlineNode] = []
        pos = 0
        for m in _RAW_LINK_RE.finditer(line):
            if m.start() > pos:
                inlines.append(Text(line[pos : m.start()]))
            if m.group(1) == "!":
                inlines.append(ImageInline(src=m.group(3), alt=m.group(2)))
            else:
                inlines.append(Link(href=m.group(3), title="", inlines=(Text(m.group(2)),)))
            pos = m.end()
        if pos < len(line):
            inlines.append(Text(line[pos:]))
        blocks.append(Para(inlines=tuple(inlines) or (Text(line),), line=line_no))
        i += 1
    title = ""
    if blocks and isinstance(blocks[0], Heading) and blocks[0].level == 1:
        title = blocks[0].raw_text
    return Document(meta={}, title=title, blocks=tuple(blocks), source_path=source_path)


def lint_document(
    doc: Document,
    preset: Preset | None = None,
    manifest: ProjectManifest | None = None,
    raw_text: str | None = None,
    resolved_engine: str = "",
    resolved_pdf_standard: str = "",
    *,
    allow_raw_mermaid: bool = False,
    allow_audit_tokens: bool = False,
    strict: bool = False,
    strict_external: bool = False,
    vale_config: Path | None = None,
    base_dir: Path | None = None,
    path_label: str = "",
) -> AuditReport:
    """Run all IR and raw-text lint checks (`HF-L001`..`HF-L028`) on a Document."""
    findings: list[Finding] = []
    label = path_label or (str(doc.source_path) if doc.source_path else "")
    effective_base_dir = base_dir or (doc.source_path.parent if doc.source_path else None)
    external_failed = False

    if raw_text is not None:
        findings.extend(_check_gfm_tables(raw_text, label))
        findings.extend(_check_balanced_dollars(raw_text, label))

    # HF-L003: Raw / unresolved Mermaid
    mermaid_lines_reported: set[int] = set()
    for block in _walk_blocks(doc.blocks):
        if isinstance(block, MermaidBlock):
            if block.line:
                mermaid_lines_reported.add(block.line)
            if not block.svg_bytes:
                sev = Severity.WARNING if allow_raw_mermaid else Severity.ERROR
                findings.append(
                    Finding(
                        rule_id="HF-L003",
                        severity=sev,
                        message="Unresolved/raw Mermaid diagram block.",
                        path=label,
                        line=block.line,
                        context=block.diagram_id or block.raw.strip().splitlines()[0][:80]
                        if block.raw.strip()
                        else "",
                    )
                )
    if raw_text is not None:
        prev_in_code = False
        for line_no, line, in_code in _iter_non_code_lines(raw_text):
            if in_code and not prev_in_code:
                m = _FENCE_OPEN_RE.match(line)
                if m and m.group(2).strip().lower() == "mermaid" and line_no not in mermaid_lines_reported:
                    sev = Severity.WARNING if allow_raw_mermaid else Severity.ERROR
                    findings.append(
                        Finding(
                            rule_id="HF-L003",
                            severity=sev,
                            message="Raw fenced Mermaid diagram block.",
                            path=label,
                            line=line_no,
                        )
                    )
            prev_in_code = in_code

    # Collect links and images
    links, images = _collect_doc_targets(doc)
    all_targets = [*links, *images]

    # HF-L004: Banned URLs from manifest
    banned_urls: list[str] = []
    if manifest is not None:
        raw_banned = manifest.lint.get("banned_urls", [])
        if isinstance(raw_banned, list):
            banned_urls = [str(item) for item in raw_banned if str(item)]
    if banned_urls:
        seen_banned: set[tuple[str, str]] = set()
        for target, line, _kind in all_targets:
            for pat in banned_urls:
                if _url_matches_banned(target, pat) and (target, pat) not in seen_banned:
                    seen_banned.add((target, pat))
                    findings.append(
                        Finding(
                            rule_id="HF-L004",
                            severity=Severity.ERROR,
                            message=f"URL matches banned pattern {pat!r}.",
                            path=label,
                            line=line,
                            context=target[:120],
                        )
                    )
        if raw_text is not None:
            for line_no, line, _in_code in _iter_non_code_lines(raw_text):
                for url_m in _URL_IN_TEXT_RE.finditer(line):
                    url = url_m.group(0)
                    for pat in banned_urls:
                        if _url_matches_banned(url, pat) and (url, pat) not in seen_banned:
                            seen_banned.add((url, pat))
                            findings.append(
                                Finding(
                                    rule_id="HF-L004",
                                    severity=Severity.ERROR,
                                    message=f"URL matches banned pattern {pat!r}.",
                                    path=label,
                                    line=line_no,
                                    context=url[:120],
                                )
                            )

    # HF-L005: Broken relative links / missing images / line anchors / file://
    for target, line, kind in all_targets:
        findings.extend(
            _check_link_target(
                target,
                line,
                kind,
                base_dir=effective_base_dir,
                raw_text=raw_text,
                path_label=label,
            )
        )

    # HF-L006: PII / path / Drive-ID / token scan
    extra_pii: list[re.Pattern[str]] = []
    if manifest is not None:
        raw_extra = manifest.lint.get("extra_pii_patterns", [])
        if isinstance(raw_extra, list):
            for pat_str in raw_extra:
                try:
                    extra_pii.append(re.compile(str(pat_str)))
                except re.error:
                    continue
    pii_haystack = raw_text if raw_text is not None else _flatten_doc_text(doc, include_meta=True)
    seen_pii: set[tuple[str, int, str]] = set()
    for match in scan_pii(pii_haystack, extra_patterns=extra_pii):
        key = (match.rule_id, match.line, match.match_text)
        if key in seen_pii:
            continue
        seen_pii.add(key)
        findings.append(
            Finding(
                rule_id="HF-L006",
                severity=(
                    Severity.WARNING if match.rule_id in ADVISORY_PII_RULES else Severity.ERROR
                ),
                message=f"PII/secret/local-path leak detected ({match.rule_id}).",
                path=label,
                line=match.line,
                col=match.col,
                context=_redact_pii_context(match.rule_id, match.match_text),
            )
        )
    if raw_text is not None:
        # Also scan link/image targets and doc meta that might not appear verbatim in raw_text
        extra_targets = "\n".join(
            [t for t, _l, _k in all_targets]
            + [str(v) for v in doc.meta.values() if isinstance(v, str)]
        )
        if extra_targets:
            for match in scan_pii(extra_targets, extra_patterns=extra_pii):
                if (match.rule_id, match.match_text) in {(r, m) for r, _l, m in seen_pii}:
                    continue
                seen_pii.add((match.rule_id, match.line, match.match_text))
                findings.append(
                    Finding(
                        rule_id="HF-L006",
                        severity=(
                            Severity.WARNING
                            if match.rule_id in ADVISORY_PII_RULES
                            else Severity.ERROR
                        ),
                        message=f"PII/secret/local-path leak detected ({match.rule_id}).",
                        path=label,
                        line=0,
                        col=match.col,
                        context=_redact_pii_context(match.rule_id, match.match_text),
                    )
                )

    full_text = _flatten_doc_text(doc, include_code=True, include_meta=True)
    prose_and_headings = _flatten_doc_text(doc, include_code=False, include_meta=False)
    has_leading_h1 = bool(
        doc.blocks and isinstance(doc.blocks[0], Heading) and doc.blocks[0].level == 1
    )
    if doc.title and not has_leading_h1:
        prose_and_headings = f"{doc.title}\n{prose_and_headings}" if prose_and_headings else doc.title

    # HF-L007: required_tokens (manifest) and require_sections (preset)
    if manifest is not None:
        req_tokens = manifest.lint.get("required_tokens", [])
        if isinstance(req_tokens, list):
            haystack = raw_text if raw_text is not None else full_text
            for tok in req_tokens:
                tok_str = str(tok)
                if tok_str and tok_str not in haystack:
                    findings.append(
                        Finding(
                            rule_id="HF-L007",
                            severity=Severity.ERROR,
                            message=f"Missing required manifest token: {tok_str!r}.",
                            path=label,
                        )
                    )
    if preset is not None and preset.editorial.require_sections:
        heading_texts = [
            (b.raw_text or _inlines_text(b.inlines)).strip().lower()
            for b in _walk_blocks(doc.blocks)
            if isinstance(b, Heading)
        ]
        for req_sec in preset.editorial.require_sections:
            needle = req_sec.strip().lower()
            if not any(needle in ht for ht in heading_texts):
                findings.append(
                    Finding(
                        rule_id="HF-L007",
                        severity=Severity.ERROR,
                        message=f"Missing required section heading: {req_sec!r}.",
                        path=label,
                    )
                )

    # HF-L008: Heading hierarchy
    enforce_headings = bool(
        (preset is not None and preset.editorial.heading_no_skip)
        or _is_ua1_typst(resolved_engine, resolved_pdf_standard)
    )
    findings.extend(_check_headings(doc, enforce=enforce_headings, path_label=label))

    # HF-L009: No italics
    if preset is not None and preset.editorial.no_italics:
        for block in _walk_blocks(doc.blocks):
            for node, line in _block_inlines(block):
                if isinstance(node, Emph):
                    findings.append(
                        Finding(
                            rule_id="HF-L009",
                            severity=Severity.ERROR,
                            message="Italics (Emph) forbidden by active preset.",
                            path=label,
                            line=line,
                            context=_inlines_text(node.inlines)[:80],
                        )
                    )

    # HF-L010: Audio-Tactile Visual Description required
    if preset is not None and preset.editorial.atvd_required:
        findings.extend(_check_atvd(doc, full_text, label))

    # HF-L011: Forbid parsed math nodes when "math" in preset.editorial.forbid
    if preset is not None and "math" in [str(x).lower() for x in preset.editorial.forbid]:
        for block in _walk_blocks(doc.blocks):
            if isinstance(block, MathBlock):
                findings.append(
                    Finding(
                        rule_id="HF-L011",
                        severity=Severity.ERROR,
                        message="MathBlock is forbidden by active preset.",
                        path=label,
                        line=block.line,
                        context=block.raw[:80],
                    )
                )
            for node, line in _block_inlines(block):
                if isinstance(node, MathInline):
                    findings.append(
                        Finding(
                            rule_id="HF-L011",
                            severity=Severity.ERROR,
                            message="MathInline is forbidden by active preset.",
                            path=label,
                            line=line,
                            context=node.raw[:80],
                        )
                    )

    # HF-L012: Ban raw internal audit tokens in body
    if preset is not None and preset.editorial.ban_audit_tokens and not allow_audit_tokens:
        for block in _walk_blocks(doc.blocks):
            if isinstance(block, (CodeBlock, MermaidBlock, ThematicBreak)):
                continue
            text = ""
            if isinstance(block, Heading):
                text = block.raw_text or _inlines_text(block.inlines, include_code=False)
            elif isinstance(block, Para):
                text = _inlines_text(block.inlines, include_code=False)
            elif isinstance(block, Alert):
                text = _inlines_text(block.title_inlines, include_code=False)
            elif isinstance(block, Table):
                cells = list(block.headers) + [c for row in block.rows for c in row]
                text = " ".join(_inlines_text(c, include_code=False) for c in cells)
            elif isinstance(block, Figure):
                text = block.alt + " " + _inlines_text(block.caption_inlines, include_code=False)
            elif isinstance(block, ActivityBox):
                text = block.title
            if text:
                for m in _AUDIT_TOKEN_RE.finditer(text):
                    findings.append(
                        Finding(
                            rule_id="HF-L012",
                            severity=Severity.ERROR,
                            message=f"Raw internal audit token {m.group(0)!r} in document body.",
                            path=label,
                            line=block.line,
                            context=text[:80],
                        )
                    )

    # Metrics
    body_word_count = _count_words(prose_and_headings)
    sentence_lengths: list[int] = []

    if preset is not None:
        ed = preset.editorial
        measure_ch = max(20, preset.typography.measure_ch_max or 75)

        # HF-L020: Word budget
        if ed.words_min is not None and body_word_count < ed.words_min:
            findings.append(
                Finding(
                    rule_id="HF-L020",
                    severity=Severity.WARNING,
                    message=f"Word count ({body_word_count}) is below minimum ({ed.words_min}).",
                    path=label,
                )
            )
        if ed.words_max is not None and body_word_count > ed.words_max:
            findings.append(
                Finding(
                    rule_id="HF-L020",
                    severity=Severity.WARNING,
                    message=f"Word count ({body_word_count}) exceeds maximum ({ed.words_max}).",
                    path=label,
                )
            )

        # HF-L021: Paragraph line/word cap
        if ed.max_para_words is not None or ed.max_para_lines is not None:
            for block in _walk_blocks(doc.blocks):
                if not isinstance(block, Para):
                    continue
                para_text = _inlines_text(block.inlines, include_code=True)
                pw = _count_words(para_text)
                if ed.max_para_words is not None and pw > ed.max_para_words:
                    findings.append(
                        Finding(
                            rule_id="HF-L021",
                            severity=Severity.WARNING,
                            message=(
                                f"Paragraph has {pw} words (cap: {ed.max_para_words})."
                            ),
                            path=label,
                            line=block.line,
                            context=para_text[:80],
                        )
                    )
                if ed.max_para_lines is not None:
                    est_lines = sum(
                        max(1, math.ceil(len(seg) / measure_ch))
                        for seg in para_text.splitlines()
                    ) or 1
                    if est_lines > ed.max_para_lines:
                        findings.append(
                            Finding(
                                rule_id="HF-L021",
                                severity=Severity.WARNING,
                                message=(
                                    f"Paragraph estimated at {est_lines} lines "
                                    f"(cap: {ed.max_para_lines})."
                                ),
                                path=label,
                                line=block.line,
                                context=para_text[:80],
                            )
                        )

        # HF-L022: Table column cap
        if ed.max_table_cols_warn is not None:
            for block in _walk_blocks(doc.blocks):
                if not isinstance(block, Table):
                    continue
                cols = max([len(block.headers)] + [len(r) for r in block.rows], default=0)
                if cols > ed.max_table_cols_warn:
                    findings.append(
                        Finding(
                            rule_id="HF-L022",
                            severity=Severity.WARNING,
                            message=(
                                f"Table has {cols} columns "
                                f"(advisory cap: {ed.max_table_cols_warn})."
                            ),
                            path=label,
                            line=block.line,
                        )
                    )

        # HF-L023: Bullet bold lead-in anchor
        if ed.bold_anchor_min_words is not None:
            for block in _walk_blocks(doc.blocks):
                if not isinstance(block, ListBlock) or block.ordered:
                    continue
                for item in block.items:
                    first_para = next((b for b in item.blocks if isinstance(b, Para)), None)
                    if first_para is None:
                        continue
                    item_text = _inlines_text(first_para.inlines)
                    iw = _count_words(item_text)
                    if iw < ed.bold_anchor_min_words:
                        continue
                    has_bold_lead = False
                    for node in first_para.inlines:
                        if isinstance(node, Text) and not node.text.strip():
                            continue
                        if isinstance(node, Strong) or (
                            isinstance(node, Link)
                            and any(isinstance(sub, Strong) for sub in node.inlines)
                        ):
                            has_bold_lead = True
                        break
                    if not has_bold_lead:
                        findings.append(
                            Finding(
                                rule_id="HF-L023",
                                severity=Severity.WARNING,
                                message=(
                                    f"Bullet ({iw} words) is missing a bold lead-in anchor "
                                    f"(threshold: {ed.bold_anchor_min_words} words)."
                                ),
                                path=label,
                                line=item.line or block.line,
                                context=item_text[:80],
                            )
                        )

        # HF-L024: Spatial / color-only references
        if ed.no_spatial_color_only:
            for block in _walk_blocks(doc.blocks):
                if isinstance(block, (CodeBlock, MermaidBlock, ThematicBreak)):
                    continue
                text = ""
                if isinstance(block, Para):
                    text = _inlines_text(block.inlines, include_code=False)
                elif isinstance(block, Heading):
                    text = block.raw_text
                elif isinstance(block, Alert):
                    text = _inlines_text(block.title_inlines, include_code=False)
                elif isinstance(block, Figure):
                    text = block.alt + " " + _inlines_text(block.caption_inlines, include_code=False)
                if not text:
                    continue
                for pat in _SPATIAL_COLOR_PATTERNS:
                    m = pat.search(text)
                    if m:
                        findings.append(
                            Finding(
                                rule_id="HF-L024",
                                severity=Severity.WARNING,
                                message=f"Spatial or color-only reference detected: {m.group(0)!r}.",
                                path=label,
                                line=block.line,
                                context=text[:80],
                            )
                        )
                        break

        # HF-L025: Sentence length heuristic
        for block in _walk_blocks(doc.blocks):
            if not isinstance(block, Para):
                continue
            para_text = _inlines_text(block.inlines, include_code=False).strip()
            for raw_sent in _SENTENCE_SPLIT_RE.split(para_text):
                sent = raw_sent.strip()
                if not sent:
                    continue
                sw = _count_words(sent)
                if sw == 0:
                    continue
                sentence_lengths.append(sw)
                if ed.sentence_len_warn is not None and sw > ed.sentence_len_warn:
                    findings.append(
                        Finding(
                            rule_id="HF-L025",
                            severity=Severity.WARNING,
                            message=(
                                f"Sentence has {sw} words (warning threshold: "
                                f"{ed.sentence_len_warn})."
                            ),
                            path=label,
                            line=block.line,
                            context=sent[:80],
                        )
                    )
        if sentence_lengths:
            mean_len = sum(sentence_lengths) / len(sentence_lengths)
            if (
                ed.sentence_len_mean_min is not None and mean_len < ed.sentence_len_mean_min
            ) or (
                ed.sentence_len_mean_max is not None and mean_len > ed.sentence_len_mean_max
            ):
                findings.append(
                    Finding(
                        rule_id="HF-L025",
                        severity=Severity.WARNING,
                        message=(
                            f"Mean sentence length ({mean_len:.1f} words) is outside target range "
                            f"[{ed.sentence_len_mean_min}, {ed.sentence_len_mean_max}]."
                        ),
                        path=label,
                    )
                )

        # HF-L026 (HF-L-KIDS-HAZARD): Physical-hazard tokens inside kids ActivityBox
        if ed.kids_hazard_check or preset.slug == "kids":
            target_heading = (ed.activity_heading or "try it yourself").lower()
            for block in _walk_blocks(doc.blocks):
                if not isinstance(block, ActivityBox):
                    continue
                title_lower = block.title.lower()
                if "try it yourself" not in title_lower and target_heading not in title_lower:
                    continue
                box_text = _flatten_blocks_text(block.blocks)
                for hazard_label, pat in _KIDS_HAZARD_PATTERNS:
                    if pat.search(box_text):
                        findings.append(
                            Finding(
                                rule_id="HF-L026",
                                severity=Severity.WARNING,
                                message=(
                                    f"Physical hazard token {hazard_label!r} inside kids "
                                    f"activity box {block.title!r}."
                                ),
                                path=label,
                                line=block.line,
                                context=f"HF-L-KIDS-HAZARD: {hazard_label}",
                            )
                        )

        # HF-L027: executive-brief max_kpis / max_matrix_dim
        findings.extend(_check_kpis_and_matrix(doc, preset, label))

    # HF-L028: Optional vale check
    cfg = vale_config
    if cfg is None and manifest is not None and manifest.lint.get("vale_config"):
        cfg = manifest.root_dir / str(manifest.lint["vale_config"])
    if cfg is not None and doc.source_path is not None and doc.source_path.is_file():
        vale_findings, external_failed = _run_vale_check(
            doc.source_path,
            cfg,
            strict_external=strict_external,
            path_label=label,
        )
        findings.extend(vale_findings)

    has_error = any(f.severity == Severity.ERROR for f in findings)
    has_warning = any(f.severity == Severity.WARNING for f in findings)
    ok = not has_error and not (strict and has_warning) and not external_failed

    metrics: dict[str, Any] = {
        "word_count": body_word_count,
        "error_count": sum(1 for f in findings if f.severity == Severity.ERROR),
        "warning_count": sum(1 for f in findings if f.severity == Severity.WARNING),
        "info_count": sum(1 for f in findings if f.severity == Severity.INFO),
        "external_failed": external_failed,
    }
    if sentence_lengths:
        metrics["sentence_count"] = len(sentence_lengths)
        metrics["mean_sentence_words"] = round(sum(sentence_lengths) / len(sentence_lengths), 2)

    return AuditReport(tool="lint", ok=ok, findings=findings, metrics=metrics)


def lint_raw_text(
    text: str,
    preset: Preset | None = None,
    manifest: ProjectManifest | None = None,
    source_path: Path | None = None,
    resolved_engine: str = "",
    resolved_pdf_standard: str = "",
    *,
    allow_raw_mermaid: bool = False,
    allow_audit_tokens: bool = False,
    strict: bool = False,
    strict_external: bool = False,
    vale_config: Path | None = None,
) -> AuditReport:
    """Lint raw Markdown text, lazy-importing parse.markdown.build_document when available."""
    doc: Document | None = None
    mermaid_exc_finding: Finding | None = None
    try:
        from hyperfocused.parse.markdown import build_document

        doc = build_document(
            text,
            source_path=source_path,
            preset=preset,
            mermaid_map=manifest.mermaid_map if manifest else None,
            project_root=manifest.root_dir if manifest else None,
            allow_raw_mermaid=allow_raw_mermaid,
            custom_callouts=manifest.callouts if manifest else (),
        )
    except MermaidResolutionError as exc:
        orig = exc.finding
        mermaid_exc_finding = Finding(
            rule_id="HF-L003",
            severity=Severity.ERROR,
            message=str(exc) or "Unresolved/raw Mermaid diagram block.",
            path=orig.path or (str(source_path) if source_path else ""),
            line=orig.line,
            context=orig.context,
        )
        doc = _minimal_doc_from_raw(text, source_path=source_path)
    except (ImportError, ModuleNotFoundError, NotImplementedError):
        doc = _minimal_doc_from_raw(text, source_path=source_path)
    except RuntimeError as exc:
        if "missing dependency" in str(exc):
            doc = _minimal_doc_from_raw(text, source_path=source_path)
        else:
            raise

    report = lint_document(
        doc,
        preset=preset,
        manifest=manifest,
        raw_text=text,
        resolved_engine=resolved_engine,
        resolved_pdf_standard=resolved_pdf_standard,
        allow_raw_mermaid=allow_raw_mermaid,
        allow_audit_tokens=allow_audit_tokens,
        strict=strict,
        strict_external=strict_external,
        vale_config=vale_config,
        base_dir=source_path.parent if source_path else None,
        path_label=str(source_path) if source_path else "",
    )
    if mermaid_exc_finding is not None:
        merged: list[Finding] = []
        replaced = False
        for existing in report.findings:
            if (
                not replaced
                and existing.rule_id == "HF-L003"
                and (mermaid_exc_finding.line == 0 or existing.line == mermaid_exc_finding.line)
            ):
                merged.append(mermaid_exc_finding)
                replaced = True
            else:
                merged.append(existing)
        if not replaced:
            merged.append(mermaid_exc_finding)
        metrics = dict(report.metrics)
        metrics["error_count"] = sum(1 for f in merged if f.severity == Severity.ERROR)
        metrics["warning_count"] = sum(1 for f in merged if f.severity == Severity.WARNING)
        metrics["info_count"] = sum(1 for f in merged if f.severity == Severity.INFO)
        return AuditReport(tool=report.tool, ok=False, findings=merged, metrics=metrics)
    return report


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "lint",
        help="Lint Markdown documents against editorial, accessibility, and safety rules.",
    )
    parser.add_argument("paths", nargs="+", help="Markdown file path(s) to lint.")
    parser.add_argument("--preset", default="", help="Preset slug to lint against.")
    parser.add_argument(
        "--manifest",
        default=argparse.SUPPRESS,
        help="Path to hyperfocused.toml manifest.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures.",
    )
    parser.add_argument(
        "--strict-external",
        action="store_true",
        help="Exit 4 if optional external tool (vale) is missing or fails.",
    )
    parser.add_argument(
        "--allow-raw-mermaid",
        action="store_true",
        help="Downgrade raw/unresolved Mermaid blocks from ERROR to WARNING.",
    )
    parser.add_argument(
        "--allow-audit-tokens",
        action="store_true",
        help="Allow raw DEAD_LINK / UNVERIFIED_BLOCKED tokens in body.",
    )
    parser.add_argument("--engine", default="", help="Resolved rendering engine (e.g., typst).")
    parser.add_argument(
        "--pdf-standard",
        default="",
        help="Resolved PDF standard (e.g., ua-1).",
    )
    parser.add_argument("--vale-config", default="", help="Optional path to .vale.ini config.")
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def _match_manifest_entry(
    fpath: Path, manifest: ProjectManifest
) -> DocumentSlot | EditionSpec | None:
    """Resolve a file path to its matching manifest DocumentSlot or EditionSpec."""
    resolved_file = fpath.resolve()
    for slot in manifest.documents:
        if (manifest.root_dir / slot.path).resolve() == resolved_file:
            return slot
    best_ed: EditionSpec | None = None
    best_depth = -1
    for ed in manifest.curiosities:
        ed_dir = (manifest.root_dir / ed.source_dir).resolve()
        if resolved_file.is_relative_to(ed_dir) and len(ed_dir.parts) > best_depth:
            best_ed = ed
            best_depth = len(ed_dir.parts)
    return best_ed


def run(args: argparse.Namespace) -> int:
    emit_json = bool(getattr(args, "json", False))
    manifest_arg = getattr(args, "manifest", None)
    manifest: ProjectManifest | None = None
    try:
        if manifest_arg:
            manifest = load_manifest(Path(manifest_arg))
        else:
            first_path = Path(args.paths[0])
            discovered = find_manifest(first_path)
            if discovered is not None:
                manifest = load_manifest(discovered)
    except ManifestError as exc:
        sys.stderr.write(f"hyperfocused lint: {exc}\n")
        return int(ExitCode.USAGE)

    profiles_dir = manifest.root_dir / manifest.profiles_dir if manifest else None
    preset_cache: dict[str, Preset] = {}

    def _get_preset(slug: str) -> Preset:
        if slug not in preset_cache:
            preset_cache[slug] = load_preset(slug, profiles_dir=profiles_dir)
        return preset_cache[slug]

    cli_preset: Preset | None = None
    if args.preset:
        try:
            cli_preset = _get_preset(args.preset)
        except PresetError as exc:
            sys.stderr.write(f"hyperfocused lint: {exc}\n")
            return int(ExitCode.USAGE)

    cli_engine = str(args.engine or "").strip()
    cli_pdf_std = str(args.pdf_standard or "").strip()
    manifest_engine = (
        str(manifest.render.get("default_engine", "")).strip()
        if manifest is not None
        else ""
    )
    manifest_pdf_std = (
        str(manifest.render.get("pdf_standard", "")).strip()
        if manifest is not None
        else ""
    )

    vale_cfg = Path(args.vale_config) if args.vale_config else None
    all_findings: list[Finding] = []
    any_external_fail = False
    all_ok = True
    file_reports: list[dict[str, Any]] = []

    for raw_path in args.paths:
        fpath = Path(raw_path)
        if not fpath.is_file():
            sys.stderr.write(f"hyperfocused lint: file not found: {fpath}\n")
            return int(ExitCode.USAGE)

        entry = _match_manifest_entry(fpath, manifest) if manifest is not None else None
        if cli_preset is not None:
            file_preset = cli_preset
        elif entry is not None and entry.preset:
            try:
                file_preset = _get_preset(entry.preset)
            except PresetError as exc:
                sys.stderr.write(f"hyperfocused lint: {exc}\n")
                return int(ExitCode.USAGE)
        else:
            file_preset = None

        entry_engine = entry.engine.strip() if entry is not None else ""
        if cli_engine:
            resolved_engine = cli_engine
        elif file_preset is not None and file_preset.engine.enforce.strip():
            resolved_engine = file_preset.engine.enforce.strip()
        elif entry_engine and cli_preset is None:
            resolved_engine = entry_engine
        elif file_preset is not None and file_preset.engine.default.strip():
            resolved_engine = file_preset.engine.default.strip()
        else:
            resolved_engine = manifest_engine

        if cli_pdf_std:
            resolved_pdf_std = cli_pdf_std
        elif file_preset is not None and file_preset.engine.pdf_standard.strip():
            resolved_pdf_std = file_preset.engine.pdf_standard.strip()
        else:
            resolved_pdf_std = manifest_pdf_std

        text = fpath.read_text(encoding="utf-8")
        report = lint_raw_text(
            text,
            preset=file_preset,
            manifest=manifest,
            source_path=fpath,
            resolved_engine=resolved_engine,
            resolved_pdf_standard=resolved_pdf_std,
            allow_raw_mermaid=args.allow_raw_mermaid,
            allow_audit_tokens=args.allow_audit_tokens,
            strict=args.strict,
            strict_external=args.strict_external,
            vale_config=vale_cfg,
        )
        all_findings.extend(report.findings)
        if report.metrics.get("external_failed"):
            any_external_fail = True
        if not report.ok:
            all_ok = False
        file_reports.append(report.to_dict())

    if emit_json:
        print(
            json.dumps(
                {
                    "tool": "lint",
                    "ok": all_ok,
                    "findings": [f.to_dict() for f in all_findings],
                    "files": file_reports,
                },
                indent=2,
            )
        )
    elif not getattr(args, "quiet", False):
        for f in all_findings:
            loc = f"{f.path}:{f.line}" if f.line else f.path
            print(f"[{f.severity.value.upper()}] {f.rule_id} {loc}: {f.message}")
        if not all_findings:
            print(f"lint: OK ({len(args.paths)} file(s) checked)")

    if any_external_fail:
        return int(ExitCode.EXTERNAL_FAIL)
    return int(ExitCode.OK if all_ok else ExitCode.FAIL)
