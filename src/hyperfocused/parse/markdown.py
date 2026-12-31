"""Markdown-to-IR parser built on markdown-it-py with html=False strictly."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hyperfocused.presets.schema import Preset

from hyperfocused.models import CalloutSpec, Finding, Severity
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
    ListItem,
    MathBlock,
    MathInline,
    Para,
    Strong,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.parse.latex import (
    ast_to_spoken_alt,
    is_complex_math,
    is_probable_currency_span,
    parse_latex,
)
from hyperfocused.parse.mermaid import resolve_mermaid

BUILTIN_ALERT_KINDS = frozenset(
    {"NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION", "DANGER", "NOTICE"}
)

_ALT_ATTR_RE = re.compile(
    r'^\s*\{alt=(?:"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\')\}'
)
_TRAILING_ALT_LINE_RE = re.compile(
    r'^\s*(?:\{alt=(?:"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\')\})?\s*$'
)
_ALERT_HEADER_RE = re.compile(
    r"^\[!([A-Za-z][A-Za-z0-9_-]*)\](?:[ \t]+(.+))?$"
)
_TASK_PREFIX_RE = re.compile(r"^\[([ xX])\]\s+")
_CURRENCY_BEFORE_DOLLAR_RE = re.compile(
    r"(?:^|[\s(\[{,;:])(?:R|US)$", re.IGNORECASE
)
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_TEXT_ALIGN_RE = re.compile(r"text-align\s*:\s*(left|center|right)", re.IGNORECASE)
NAV_FOOTER_RE = re.compile(
    r"^\s*(?:[←→<>·•|\s–—-]*)"
    r"\[[^\]]+\]\([^)]+\)"
    r"(?:\s*[|·•–—]\s*\[[^\]]+\]\([^)]+\))*"
    r"(?:[←→<>·•|\s–—-]*)$"
)
_NAV_ARROW_RE = re.compile(r"[←→]")
_NAV_SEP_ONLY_RE = re.compile(r"^[\s|·•–—←→<>-]*$")


@dataclass
class _ParseContext:
    source_path: Path | None
    preset: Any | None
    mermaid_map: dict[str, str] | None
    project_root: Path | None
    allow_raw_mermaid: bool
    callout_specs: tuple[CalloutSpec, ...]
    md: Any
    diagnostics: list[Finding] = field(default_factory=list)


def classify_link(href: str) -> str:
    """Classify a link href as external, anchor, relative_md, file_uri, or local_other."""
    stripped = href.strip()
    if not stripped or stripped.startswith("#"):
        return "anchor"
    low = stripped.lower()
    if low.startswith("file:"):
        return "file_uri"
    if low.startswith(("http://", "https://", "mailto:", "tel:")):
        return "external"
    if _SCHEME_RE.match(stripped):
        return "external"
    path_only = stripped.split("#", 1)[0].split("?", 1)[0].lower()
    if path_only.endswith((".md", ".markdown")):
        return "relative_md"
    return "local_other"


def _unescape_attr(value: str) -> str:
    return re.sub(r'\\(["\'\\])', r"\1", value)


def _extract_alt_from_match(match: re.Match[str] | None) -> tuple[str, bool]:
    if match is None:
        return "", False
    if match.group(1) is not None:
        return _unescape_attr(match.group(1)), True
    if match.group(2) is not None:
        return _unescape_attr(match.group(2)), True
    return "", False


def _is_escaped(text: str, index: int) -> bool:
    bs = 0
    j = index - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _math_block_rule(state: Any, start_line: int, end_line: int, silent: bool) -> bool:
    if state.sCount[start_line] - state.blkIndent >= 4:
        return False

    pos = state.bMarks[start_line] + state.tShift[start_line]
    max_pos = state.eMarks[start_line]
    line = state.src[pos:max_pos]

    if line.startswith("$$"):
        open_delim, close_delim = "$$", "$$"
    elif line.startswith("\\["):
        open_delim, close_delim = "\\[", "\\]"
    else:
        return False

    after_open = line[len(open_delim) :]
    close_idx = after_open.find(close_delim)
    if close_idx >= 0 and not (close_delim == "\\]" and _is_escaped(after_open, close_idx)):
        trailing = after_open[close_idx + len(close_delim) :]
        alt_match = _TRAILING_ALT_LINE_RE.match(trailing)
        if alt_match is not None:
            if silent:
                return True
            alt_text, alt_explicit = _extract_alt_from_match(alt_match)
            token = state.push("hf_math_block", "math", 0)
            token.block = True
            token.content = after_open[:close_idx].strip()
            token.map = [start_line, start_line + 1]
            token.markup = open_delim
            token.meta = {"alt": alt_text, "alt_explicit": alt_explicit}
            state.line = start_line + 1
            return True

    # Multi-line block math
    body_lines: list[str] = []
    if after_open.strip():
        body_lines.append(after_open)

    found_close = False
    alt_text = ""
    alt_explicit = False
    next_line = start_line + 1
    while next_line < end_line:
        l_pos = state.bMarks[next_line] + state.tShift[next_line]
        l_max = state.eMarks[next_line]
        cur = state.src[l_pos:l_max]
        c_idx = cur.rfind(close_delim)
        if c_idx >= 0 and not (close_delim == "\\]" and _is_escaped(cur, c_idx)):
            trailing = cur[c_idx + len(close_delim) :]
            alt_match = _TRAILING_ALT_LINE_RE.match(trailing)
            if alt_match is not None:
                before_close = cur[:c_idx]
                if before_close.strip():
                    body_lines.append(before_close)
                alt_text, alt_explicit = _extract_alt_from_match(alt_match)
                found_close = True
                next_line += 1
                break
        body_lines.append(cur)
        next_line += 1

    if not found_close:
        return False
    if silent:
        return True

    token = state.push("hf_math_block", "math", 0)
    token.block = True
    token.content = "\n".join(body_lines).strip()
    token.map = [start_line, next_line]
    token.markup = open_delim
    token.meta = {"alt": alt_text, "alt_explicit": alt_explicit}
    state.line = next_line
    return True


def _consume_optional_alt(src: str, pos: int, max_pos: int) -> tuple[int, str, bool]:
    if pos >= max_pos:
        return pos, "", False
    match = _ALT_ATTR_RE.match(src[pos:max_pos])
    if match is None:
        return pos, "", False
    alt_text, alt_explicit = _extract_alt_from_match(match)
    return pos + match.end(), alt_text, alt_explicit


def _math_inline_rule(state: Any, silent: bool) -> bool:
    src = state.src
    pos = state.pos
    max_pos = state.posMax

    if pos >= max_pos:
        return False

    # \( ... \)
    if src[pos] == "\\":
        if pos + 1 >= max_pos or src[pos + 1] != "(":
            return False
        search_from = pos + 2
        close_idx = -1
        idx = search_from
        while idx < max_pos - 1:
            if src[idx] == "\\" and src[idx + 1] == ")" and not _is_escaped(src, idx):
                close_idx = idx
                break
            idx += 1
        if close_idx < 0:
            return False
        content = src[search_from:close_idx]
        if not content.strip():
            return False
        end_pos, alt_text, alt_explicit = _consume_optional_alt(src, close_idx + 2, max_pos)
        if not silent:
            token = state.push("hf_math_inline", "math", 0)
            token.markup = "\\("
            token.content = content.strip()
            token.meta = {"alt": alt_text, "alt_explicit": alt_explicit}
        state.pos = end_pos
        return True

    if src[pos] != "$":
        return False

    if pos > 0 and _is_escaped(src, pos):
        return False

    # Reject multi-locale currency prefixes (e.g., R$, US$, CA$, AU$, NZ$)
    if pos > 0 and _CURRENCY_BEFORE_DOLLAR_RE.search(src[:pos]):
        return False

    # Inline $$...$$
    if pos + 1 < max_pos and src[pos + 1] == "$":
        search_from = pos + 2
        close_idx = src.find("$$", search_from, max_pos)
        if close_idx < 0:
            return False
        content = src[search_from:close_idx]
        if not content.strip():
            return False
        end_pos, alt_text, alt_explicit = _consume_optional_alt(src, close_idx + 2, max_pos)
        if not silent:
            token = state.push("hf_math_inline", "math", 0)
            token.markup = "$$"
            token.content = content.strip()
            token.meta = {"alt": alt_text, "alt_explicit": alt_explicit}
        state.pos = end_pos
        return True

    # Single $...$: $(?!\s)...(?<!\s)$ guarded by currency heuristic
    if pos + 1 >= max_pos or src[pos + 1].isspace():
        return False

    search_from = pos + 1
    close_idx = -1
    idx = search_from
    while idx < max_pos:
        ch = src[idx]
        if ch == "\n":
            return False
        if ch == "`" and not _is_escaped(src, idx):
            return False
        if ch == "$" and not _is_escaped(src, idx):
            close_idx = idx
            break
        idx += 1
    if close_idx < 0 or close_idx == search_from:
        return False

    content = src[search_from:close_idx]
    if content[0].isspace() or content[-1].isspace():
        return False
    if is_probable_currency_span(content):
        return False

    end_pos, alt_text, alt_explicit = _consume_optional_alt(src, close_idx + 1, max_pos)
    if not silent:
        token = state.push("hf_math_inline", "math", 0)
        token.markup = "$"
        token.content = content
        token.meta = {"alt": alt_text, "alt_explicit": alt_explicit}
    state.pos = end_pos
    return True


def _create_md_parser() -> Any:
    try:
        from markdown_it import MarkdownIt
    except ImportError as exc:
        raise RuntimeError("missing dependency: markdown-it-py") from exc

    md = MarkdownIt("commonmark", {"html": False, "typographer": False}).enable(
        ["table", "strikethrough"]
    )
    md.block.ruler.before("fence", "hf_math_block", _math_block_rule)
    md.inline.ruler.before("escape", "hf_math_inline", _math_inline_rule)

    # Preserve file:// links as Link(kind="file_uri") so downstream lint/render reject them safely.
    default_validate = md.validateLink

    def _validate_link(url: str) -> bool:
        if url.strip().lower().startswith("file:"):
            return True
        return bool(default_validate(url))

    md.validateLink = _validate_link
    return md


def _plain_text_from_inlines(inlines: Sequence[InlineNode]) -> str:
    parts: list[str] = []
    for node in inlines:
        if isinstance(node, (Text, CodeSpan)):
            parts.append(node.text)
        elif isinstance(node, (Strong, Emph, Link)):
            parts.append(_plain_text_from_inlines(node.inlines))
        elif isinstance(node, ImageInline):
            parts.append(node.alt)
        elif isinstance(node, MathInline):
            parts.append(node.alt or node.raw)
        elif isinstance(node, LineBreak):
            parts.append(" " if node.soft else "\n")
    return "".join(parts)


def _token_line(token: Any, line_offset: int = 0) -> int:
    if token.map is not None and len(token.map) >= 1:
        return int(token.map[0]) + 1 + line_offset
    return 0


def _parse_math_node(
    raw: str,
    *,
    ctx: _ParseContext,
    line: int,
    alt_override: str,
    alt_explicit: bool,
    is_block: bool,
) -> tuple[Any, str, bool]:
    result = parse_latex(raw, source_path=ctx.source_path, line=line)
    ctx.diagnostics.extend(result.diagnostics)
    if alt_explicit:
        alt_text = alt_override
    elif result.ast is not None:
        alt_text = ast_to_spoken_alt(result.ast)
    else:
        alt_text = raw.strip() or "math expression"

    if is_block and not alt_explicit and is_complex_math(result.ast):
        ctx.diagnostics.append(
            Finding(
                rule_id="HF-MATH-ALT-AUTO",
                severity=Severity.WARNING,
                message='Complex block math uses auto-generated alt text; consider adding {alt="..."}',
                path=str(ctx.source_path or ""),
                line=line,
                context=raw[:120],
            )
        )
    return result.ast, alt_text, alt_explicit


def _convert_inlines(
    children: Sequence[Any] | None,
    *,
    ctx: _ParseContext,
    line: int = 0,
) -> tuple[InlineNode, ...]:
    if not children:
        return ()

    out: list[InlineNode] = []
    i = 0
    n = len(children)

    def _parse_until(close_type: str) -> list[InlineNode]:
        nonlocal i
        collected: list[InlineNode] = []
        while i < n:
            tok = children[i]
            if tok.type == close_type:
                i += 1
                return collected
            node = _read_one()
            if node is not None:
                collected.append(node)
        return collected

    def _read_one() -> InlineNode | None:
        nonlocal i
        tok = children[i]
        i += 1
        ttype = tok.type

        if ttype == "text":
            if not tok.content:
                return None
            return Text(tok.content)
        if ttype == "code_inline":
            return CodeSpan(tok.content)
        if ttype == "softbreak":
            return LineBreak(soft=True)
        if ttype == "hardbreak":
            return LineBreak(soft=False)
        if ttype == "strong_open":
            return Strong(tuple(_parse_until("strong_close")))
        if ttype == "em_open":
            return Emph(tuple(_parse_until("em_close")))
        if ttype == "s_open":
            # Strikethrough has no dedicated IR node; keep inner text readable
            inner = _parse_until("s_close")
            return Text(_plain_text_from_inlines(inner))
        if ttype == "link_open":
            href = str(tok.attrGet("href") or "")
            title = str(tok.attrGet("title") or "")
            inner = _parse_until("link_close")
            return Link(
                href=href,
                title=title,
                inlines=tuple(inner),
                kind=classify_link(href),
            )
        if ttype == "image":
            src = str(tok.attrGet("src") or "")
            alt = _plain_text_from_inlines(_convert_inlines(tok.children, ctx=ctx, line=line))
            return ImageInline(src=src, alt=alt)
        if ttype == "hf_math_inline":
            meta = tok.meta or {}
            ast, alt_text, alt_explicit = _parse_math_node(
                tok.content,
                ctx=ctx,
                line=line,
                alt_override=str(meta.get("alt", "")),
                alt_explicit=bool(meta.get("alt_explicit", False)),
                is_block=False,
            )
            return MathInline(
                raw=tok.content,
                ast=ast,
                alt=alt_text,
                alt_explicit=alt_explicit,
            )
        if ttype == "html_inline":
            # With html=False this should not fire, but defensively emit literal text.
            return Text(tok.content)
        if ttype in {"strong_close", "em_close", "s_close", "link_close"}:
            return None
        if tok.content:
            return Text(tok.content)
        return None

    while i < n:
        node = _read_one()
        if node is not None:
            out.append(node)
    return tuple(out)


def parse_markdown_inline(
    text: str,
    *,
    source_path: Path | None = None,
    line: int = 0,
) -> tuple[InlineNode, ...]:
    """Parse an inline Markdown snippet into IR InlineNode tuples (html=False)."""
    md = _create_md_parser()
    ctx = _ParseContext(
        source_path=source_path,
        preset=None,
        mermaid_map=None,
        project_root=None,
        allow_raw_mermaid=False,
        callout_specs=(),
        md=md,
    )
    tokens = md.parseInline(text, {})
    if not tokens:
        return ()
    return _convert_inlines(tokens[0].children, ctx=ctx, line=line)


def _match_title_callout(title_text: str, specs: Sequence[CalloutSpec]) -> CalloutSpec | None:
    if not title_text.strip():
        return None
    for spec in specs:
        pattern = (spec.title_match or "").strip()
        if not pattern:
            continue
        try:
            if re.search(pattern, title_text, re.IGNORECASE):
                return spec
        except re.error:
            if pattern.casefold() in title_text.casefold():
                return spec
    return None


def _resolve_alert_kind(
    raw_kind: str, title_plain: str, specs: Sequence[CalloutSpec]
) -> str:
    upper = raw_kind.upper()
    matched = _match_title_callout(title_plain, specs)
    if matched is not None and matched.kind:
        return matched.kind.upper()
    return upper


def _find_matching_close(tokens: Sequence[Any], start_idx: int, open_type: str, close_type: str) -> int:
    depth = 0
    for j in range(start_idx, len(tokens)):
        ttype = tokens[j].type
        if ttype == open_type:
            depth += 1
        elif ttype == close_type:
            depth -= 1
            if depth == 0:
                return j
    return len(tokens)


def _classify_table_size(ncols: int) -> str:
    if ncols <= 4:
        return "compact"
    if ncols <= 6:
        return "med"
    if ncols <= 8:
        return "wide"
    return "xwide"


def _extract_alignment(tok: Any) -> str:
    style = str(tok.attrGet("style") or "")
    match = _TEXT_ALIGN_RE.search(style)
    return match.group(1).lower() if match else ""


def _parse_table(
    tokens: Sequence[Any],
    *,
    ctx: _ParseContext,
    line: int,
) -> Table:
    headers: list[tuple[InlineNode, ...]] = []
    alignments: list[str] = []
    rows: list[tuple[tuple[InlineNode, ...], ...]] = []

    in_head = False
    in_body = False
    cur_row: list[tuple[InlineNode, ...]] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        ttype = tok.type
        if ttype == "thead_open":
            in_head = True
        elif ttype == "thead_close":
            in_head = False
        elif ttype == "tbody_open":
            in_body = True
        elif ttype == "tbody_close":
            in_body = False
        elif ttype == "tr_open":
            cur_row = []
        elif ttype == "tr_close":
            if in_head and not headers:
                headers = cur_row
            elif in_body:
                rows.append(tuple(cur_row))
        elif ttype in {"th_open", "td_open"}:
            if ttype == "th_open" and in_head:
                alignments.append(_extract_alignment(tok))
            if i + 1 < len(tokens) and tokens[i + 1].type == "inline":
                cell = _convert_inlines(tokens[i + 1].children, ctx=ctx, line=line)
                i += 1
            else:
                cell = ()
            cur_row.append(cell)
        i += 1

    ncols = max([len(headers)] + [len(r) for r in rows] + [0])
    total_rows = (1 if headers else 0) + len(rows)
    return Table(
        headers=tuple(headers),
        alignments=tuple(alignments),
        rows=tuple(rows),
        size_class=_classify_table_size(ncols),
        is_short=total_rows <= 7,
        line=line,
    )


def _strip_task_prefix(blocks: list[BlockNode]) -> tuple[bool | None, list[BlockNode]]:
    if not blocks or not isinstance(blocks[0], Para) or not blocks[0].inlines:
        return None, blocks
    first_para = blocks[0]
    first_inline = first_para.inlines[0]
    if not isinstance(first_inline, Text):
        return None, blocks
    match = _TASK_PREFIX_RE.match(first_inline.text)
    if match is None:
        return None, blocks
    checked = match.group(1).lower() == "x"
    remaining_text = first_inline.text[match.end() :]
    new_inlines: list[InlineNode] = []
    if remaining_text:
        new_inlines.append(Text(remaining_text))
    new_inlines.extend(first_para.inlines[1:])
    new_blocks = [Para(tuple(new_inlines), line=first_para.line), *blocks[1:]]
    return checked, new_blocks


def _parse_list(
    tokens: Sequence[Any],
    *,
    ordered: bool,
    start: int,
    ctx: _ParseContext,
    line: int,
    line_offset: int,
) -> ListBlock:
    items: list[ListItem] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == "list_item_open":
            close_idx = _find_matching_close(tokens, i, "list_item_open", "list_item_close")
            item_line = _token_line(tok, line_offset)
            inner_blocks = _convert_blocks(tokens[i + 1 : close_idx], ctx=ctx, line_offset=line_offset)
            if not ordered:
                checked, inner_blocks = _strip_task_prefix(inner_blocks)
            else:
                checked = None
            items.append(ListItem(checked=checked, blocks=tuple(inner_blocks), line=item_line))
            i = close_idx + 1
            continue
        i += 1
    return ListBlock(ordered=ordered, start=start, items=tuple(items), line=line)


def _parse_blockquote(
    inner_tokens: Sequence[Any],
    *,
    ctx: _ParseContext,
    line: int,
    line_offset: int,
) -> Alert:
    # Check if the first inner block is a paragraph starting with [!KIND] or matching title_match.
    if (
        len(inner_tokens) >= 3
        and inner_tokens[0].type == "paragraph_open"
        and inner_tokens[1].type == "inline"
        and inner_tokens[2].type == "paragraph_close"
    ):
        first_para_line = _token_line(inner_tokens[0], line_offset)
        raw_content = inner_tokens[1].content
        parts = raw_content.split("\n", 1)
        first_line = parts[0]
        rest_content = parts[1] if len(parts) > 1 else ""

        header_match = _ALERT_HEADER_RE.match(first_line.strip())
        if header_match is not None:
            raw_kind = header_match.group(1).upper()
            title_md = (header_match.group(2) or "").strip()
            title_inlines: tuple[InlineNode, ...] = ()
            if title_md:
                parsed_title = ctx.md.parseInline(title_md, {})
                if parsed_title:
                    title_inlines = _convert_inlines(
                        parsed_title[0].children, ctx=ctx, line=first_para_line
                    )
            title_plain = _plain_text_from_inlines(title_inlines)
            kind = _resolve_alert_kind(raw_kind, title_plain, ctx.callout_specs)

            body_blocks: list[BlockNode] = []
            if rest_content.strip():
                rest_tokens = ctx.md.parse(rest_content, {})
                body_blocks.extend(
                    _convert_blocks(rest_tokens, ctx=ctx, line_offset=first_para_line)
                )
            body_blocks.extend(
                _convert_blocks(inner_tokens[3:], ctx=ctx, line_offset=line_offset)
            )
            return Alert(
                kind=kind,
                title_inlines=title_inlines,
                blocks=tuple(body_blocks),
                line=line,
            )

        # Check custom callout title_match without [!KIND] marker without mutating diagnostics on miss
        has_title_match = any((spec.title_match or "").strip() for spec in ctx.callout_specs)
        if has_title_match:
            scratch_ctx = _ParseContext(
                source_path=ctx.source_path,
                preset=ctx.preset,
                mermaid_map=ctx.mermaid_map,
                project_root=ctx.project_root,
                allow_raw_mermaid=ctx.allow_raw_mermaid,
                callout_specs=ctx.callout_specs,
                md=ctx.md,
            )
            first_line_inlines_tok = ctx.md.parseInline(first_line, {})
            title_inlines = ()
            first_line_plain = first_line
            if first_line_inlines_tok:
                title_inlines = _convert_inlines(
                    first_line_inlines_tok[0].children, ctx=scratch_ctx, line=first_para_line
                )
                first_line_plain = _plain_text_from_inlines(title_inlines)
            matched_spec = _match_title_callout(first_line_plain, ctx.callout_specs)
            if matched_spec is not None and matched_spec.kind:
                ctx.diagnostics.extend(scratch_ctx.diagnostics)
                body_blocks = []
                if rest_content.strip():
                    rest_tokens = ctx.md.parse(rest_content, {})
                    body_blocks.extend(
                        _convert_blocks(rest_tokens, ctx=ctx, line_offset=first_para_line)
                    )
                body_blocks.extend(
                    _convert_blocks(inner_tokens[3:], ctx=ctx, line_offset=line_offset)
                )
                return Alert(
                    kind=matched_spec.kind.upper(),
                    title_inlines=title_inlines,
                    blocks=tuple(body_blocks),
                    line=line,
                )

    inner_blocks = _convert_blocks(inner_tokens, ctx=ctx, line_offset=line_offset)
    return Alert(kind="QUOTE", title_inlines=(), blocks=tuple(inner_blocks), line=line)


def _convert_blocks(
    tokens: Sequence[Any],
    *,
    ctx: _ParseContext,
    line_offset: int = 0,
) -> list[BlockNode]:
    blocks: list[BlockNode] = []
    i = 0
    n = len(tokens)

    while i < n:
        tok = tokens[i]
        ttype = tok.type
        line = _token_line(tok, line_offset)

        if ttype == "heading_open":
            level = int(tok.tag[1]) if len(tok.tag) >= 2 and tok.tag[1].isdigit() else 1
            close_idx = _find_matching_close(tokens, i, "heading_open", "heading_close")
            inlines: tuple[InlineNode, ...] = ()
            if i + 1 < close_idx and tokens[i + 1].type == "inline":
                inlines = _convert_inlines(tokens[i + 1].children, ctx=ctx, line=line)
            raw_text = _plain_text_from_inlines(inlines).strip()
            blocks.append(Heading(level=level, inlines=inlines, raw_text=raw_text, line=line))
            i = close_idx + 1
            continue

        if ttype == "paragraph_open":
            close_idx = _find_matching_close(tokens, i, "paragraph_open", "paragraph_close")
            inlines = ()
            if i + 1 < close_idx and tokens[i + 1].type == "inline":
                inlines = _convert_inlines(tokens[i + 1].children, ctx=ctx, line=line)
            blocks.append(Para(inlines=inlines, line=line))
            i = close_idx + 1
            continue

        if ttype == "blockquote_open":
            close_idx = _find_matching_close(tokens, i, "blockquote_open", "blockquote_close")
            alert = _parse_blockquote(
                tokens[i + 1 : close_idx],
                ctx=ctx,
                line=line,
                line_offset=line_offset,
            )
            blocks.append(alert)
            i = close_idx + 1
            continue

        if ttype in {"bullet_list_open", "ordered_list_open"}:
            close_type = "bullet_list_close" if ttype == "bullet_list_open" else "ordered_list_close"
            close_idx = _find_matching_close(tokens, i, ttype, close_type)
            ordered = ttype == "ordered_list_open"
            start_attr = tok.attrGet("start")
            start = int(start_attr) if ordered and start_attr is not None else 1
            blocks.append(
                _parse_list(
                    tokens[i + 1 : close_idx],
                    ordered=ordered,
                    start=start,
                    ctx=ctx,
                    line=line,
                    line_offset=line_offset,
                )
            )
            i = close_idx + 1
            continue

        if ttype == "table_open":
            close_idx = _find_matching_close(tokens, i, "table_open", "table_close")
            blocks.append(_parse_table(tokens[i + 1 : close_idx], ctx=ctx, line=line))
            i = close_idx + 1
            continue

        if ttype == "fence":
            info = (tok.info or "").strip()
            lang = info.split()[0].lower() if info else ""
            if lang == "mermaid":
                m_block, m_diags = resolve_mermaid(
                    tok.content,
                    mermaid_map=ctx.mermaid_map,
                    project_root=ctx.project_root,
                    allow_raw=ctx.allow_raw_mermaid,
                    line=line,
                    source_path=ctx.source_path,
                )
                ctx.diagnostics.extend(m_diags)
                blocks.append(m_block)
            else:
                blocks.append(CodeBlock(lang=lang, text=tok.content, line=line))
            i += 1
            continue

        if ttype == "code_block":
            blocks.append(CodeBlock(lang="", text=tok.content, line=line))
            i += 1
            continue

        if ttype == "hf_math_block":
            meta = tok.meta or {}
            ast, alt_text, alt_explicit = _parse_math_node(
                tok.content,
                ctx=ctx,
                line=line,
                alt_override=str(meta.get("alt", "")),
                alt_explicit=bool(meta.get("alt_explicit", False)),
                is_block=True,
            )
            blocks.append(
                MathBlock(
                    raw=tok.content,
                    ast=ast,
                    alt=alt_text,
                    alt_explicit=alt_explicit,
                    line=line,
                )
            )
            i += 1
            continue

        if ttype == "hr":
            blocks.append(ThematicBreak(line=line))
            i += 1
            continue

        if ttype == "html_block":
            # Defensive fallback when html=False
            blocks.append(Para(inlines=(Text(tok.content),), line=line))
            i += 1
            continue

        i += 1

    return blocks


def _promote_figures(blocks: list[BlockNode]) -> list[BlockNode]:
    out: list[BlockNode] = []
    i = 0
    n = len(blocks)
    while i < n:
        blk = blocks[i]
        if isinstance(blk, Para) and blk.inlines and isinstance(blk.inlines[0], ImageInline):
            img = blk.inlines[0]
            if len(blk.inlines) == 1:
                caption: tuple[InlineNode, ...] = ()
                if (
                    i + 1 < n
                    and isinstance(blocks[i + 1], Para)
                    and len(blocks[i + 1].inlines) == 1
                    and isinstance(blocks[i + 1].inlines[0], Emph)
                ):
                    caption = blocks[i + 1].inlines[0].inlines
                    i += 1
                out.append(Figure(src=img.src, alt=img.alt, caption_inlines=caption, line=blk.line))
                i += 1
                continue
            if len(blk.inlines) >= 2 and isinstance(blk.inlines[1], LineBreak):
                caption = blk.inlines[2:]
                out.append(Figure(src=img.src, alt=img.alt, caption_inlines=caption, line=blk.line))
                i += 1
                continue
        if isinstance(blk, Alert):
            out.append(
                Alert(
                    kind=blk.kind,
                    title_inlines=blk.title_inlines,
                    blocks=tuple(_promote_figures(list(blk.blocks))),
                    line=blk.line,
                )
            )
            i += 1
            continue
        out.append(blk)
        i += 1
    return out


def _extract_meta_block(lst: ListBlock) -> dict[str, str] | None:
    if lst.ordered or not lst.items:
        return None
    meta: dict[str, str] = {}
    for item in lst.items:
        if item.checked is not None or len(item.blocks) != 1:
            return None
        para = item.blocks[0]
        if not isinstance(para, Para) or not para.inlines:
            return None
        first = para.inlines[0]
        if not isinstance(first, Strong):
            return None
        key_raw = _plain_text_from_inlines(first.inlines).strip()
        rest_plain = _plain_text_from_inlines(para.inlines[1:])
        if key_raw.endswith(":"):
            key = key_raw[:-1].strip()
            val = rest_plain.strip()
        elif rest_plain.lstrip().startswith(":"):
            key = key_raw
            val = rest_plain.lstrip()[1:].strip()
        else:
            return None
        if not key:
            return None
        meta[key] = val
    return meta


def _extract_nav_footer(para: Para) -> tuple[Link, ...] | None:
    links: list[Link] = []
    other_text_parts: list[str] = []
    for node in para.inlines:
        if isinstance(node, Link):
            links.append(node)
        elif isinstance(node, Text):
            if not _NAV_SEP_ONLY_RE.match(node.text):
                return None
            other_text_parts.append(node.text)
        elif isinstance(node, LineBreak):
            continue
        else:
            return None
    if not links:
        return None
    full_plain = _plain_text_from_inlines(para.inlines)
    has_arrow = bool(_NAV_ARROW_RE.search(full_plain))
    has_multi_sep = len(links) >= 2 and any(sep in "".join(other_text_parts) for sep in ("|", "·", "•"))
    if has_arrow or has_multi_sep:
        return tuple(links)
    return None


def _matches_activity_heading(heading_text: str, target: str) -> bool:
    h = heading_text.strip().casefold()
    t = target.strip().casefold()
    if not t:
        return False
    if h == t:
        return True
    for sep in (":", " —", " –", " -", "—", "–"):
        if h.startswith(t + sep):
            return True
    return False


def _group_activity_boxes(blocks: list[BlockNode], activity_heading: str) -> list[BlockNode]:
    target = activity_heading.strip()
    if not target:
        return blocks
    out: list[BlockNode] = []
    i = 0
    n = len(blocks)
    while i < n:
        blk = blocks[i]
        if isinstance(blk, Heading) and blk.level == 2 and _matches_activity_heading(blk.raw_text, target):
            j = i + 1
            while j < n:
                nxt = blocks[j]
                if isinstance(nxt, ThematicBreak):
                    break
                if isinstance(nxt, Heading) and nxt.level <= 2:
                    break
                j += 1
            out.append(ActivityBox(title=blk.raw_text, blocks=tuple(blocks[i + 1 : j]), line=blk.line))
            i = j
            continue
        out.append(blk)
        i += 1
    return out


def build_document(
    text: str,
    source_path: Path | None = None,
    preset: Preset | None = None,
    *,
    mermaid_map: dict[str, str] | None = None,
    project_root: Path | None = None,
    allow_raw_mermaid: bool = False,
    custom_callouts: Sequence[CalloutSpec] = (),
) -> Document:
    """Parse Markdown source into a frozen IR Document."""
    md = _create_md_parser()

    callout_specs: list[CalloutSpec] = []
    if custom_callouts:
        callout_specs.extend(custom_callouts)
    if preset is not None and preset.callouts:
        callout_specs.extend(preset.callouts)

    ctx = _ParseContext(
        source_path=source_path,
        preset=preset,
        mermaid_map=mermaid_map,
        project_root=project_root,
        allow_raw_mermaid=allow_raw_mermaid,
        callout_specs=tuple(callout_specs),
        md=md,
    )

    tokens = md.parse(text, {})
    blocks = _convert_blocks(tokens, ctx=ctx)
    blocks = _promote_figures(blocks)

    title = ""
    if blocks and isinstance(blocks[0], Heading) and blocks[0].level == 1:
        title = blocks[0].raw_text
        blocks = blocks[1:]

    meta: dict[str, Any] = {}
    if blocks and isinstance(blocks[0], ListBlock):
        extracted = _extract_meta_block(blocks[0])
        if extracted is not None:
            meta = extracted
            blocks = blocks[1:]

    nav_footer: tuple[Link, ...] = ()
    if blocks and isinstance(blocks[-1], Para):
        footer = _extract_nav_footer(blocks[-1])
        if footer is not None:
            nav_footer = footer
            blocks = blocks[:-1]

    if preset is not None and preset.editorial.activity_heading:
        blocks = _group_activity_boxes(blocks, preset.editorial.activity_heading)

    return Document(
        meta=meta,
        title=title,
        blocks=tuple(blocks),
        nav_footer=nav_footer,
        source_path=source_path,
        diagnostics=tuple(ctx.diagnostics),
    )
