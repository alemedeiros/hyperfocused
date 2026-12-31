"""HTML emitter and sandboxed headless Chrome PDF render backend."""

from __future__ import annotations

import base64
import html
import importlib
import ntpath
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from hyperfocused.models import CalloutSpec
from hyperfocused.parse.ir import (
    ActivityBox,
    Alert,
    BlockNode,
    Booklet,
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
    MathNode,
    MermaidBlock,
    Para,
    Strong,
    Table,
    Text,
    ThematicBreak,
)
from hyperfocused.presets.schema import Preset
from hyperfocused.render.backend import (
    RenderOptions,
    RenderResult,
    validate_pdf_standard,
)
from hyperfocused.render.css import build_css
from hyperfocused.svgsafe import sanitize_svg

CSP_META_TAG = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; "
    "img-src data:; "
    "style-src 'unsafe-inline'; "
    "font-src file: data:; "
    "script-src 'none'; "
    "frame-src 'none'; "
    "object-src 'none'; "
    "connect-src 'none'; "
    "media-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none';"
    '">'
)

_TOC_LEADING_NUM_RE = re.compile(r"^\d{1,2}\s*[—–\-:]\s*")
_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)
_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
_VALID_TABLE_CLASSES = frozenset({"compact", "med", "wide", "xwide", "normal"})
_ALLOWED_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
_CHROME_PATH_NAMES = ("google-chrome", "chromium", "chromium-browser", "chrome")
_DARWIN_CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
_LINUX_CHROME_PATHS = (
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

_SAFETY_TRIANGLE_SVG = (
    '<svg class="callout-icon callout-safety-triangle" data-icon="safety-triangle" '
    'viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">'
    '<polygon points="12,2 22,20 2,20" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linejoin="round"/>'
    '<line x1="12" y1="8.5" x2="12" y2="14" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round"/>'
    '<circle cx="12" cy="17.2" r="1.2" fill="currentColor"/>'
    "</svg>"
)

_CHECKBOX_UNCHECKED_SVG = (
    '<span class="task-checkbox task-unchecked" role="img" aria-label="Unchecked">'
    '<svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true">'
    '<rect x="1" y="1" width="10" height="10" rx="1.5" fill="none" '
    'stroke="currentColor" stroke-width="1.4"/>'
    "</svg></span>"
)

_CHECKBOX_CHECKED_SVG = (
    '<span class="task-checkbox task-checked" role="img" aria-label="Checked">'
    '<svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true">'
    '<rect x="1" y="1" width="10" height="10" rx="1.5" fill="none" '
    'stroke="currentColor" stroke-width="1.4"/>'
    '<polyline points="3,6.2 5.2,8.4 9.2,3.8" fill="none" stroke="currentColor" '
    'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
    "</svg></span>"
)

_CALLOUT_INFO_SVG = (
    '<svg class="callout-icon callout-info" data-icon="info" '
    'viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">'
    '<circle cx="12" cy="12" r="9.5" fill="none" stroke="currentColor" stroke-width="2"/>'
    '<line x1="12" y1="10.5" x2="12" y2="16.5" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round"/>'
    '<circle cx="12" cy="7.2" r="1.1" fill="currentColor"/>'
    "</svg>"
)


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _slug_kind(kind: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", kind.strip().lower()).strip("-")
    return slug or "note"


def _strip_toc_number(title: str) -> str:
    stripped = _TOC_LEADING_NUM_RE.sub("", title.strip()).strip()
    return stripped or title.strip()


def _build_callout_map(
    preset: Preset, alerts: Sequence[CalloutSpec]
) -> dict[str, CalloutSpec]:
    mapping: dict[str, CalloutSpec] = {}
    for spec in preset.callouts:
        mapping[spec.kind.upper()] = spec
    for spec in alerts:
        mapping[spec.kind.upper()] = spec
    return mapping


def _build_chapter_map(target: Document | Booklet) -> dict[str, str]:
    if not isinstance(target, Booklet):
        return {}
    mapping: dict[str, str] = {}
    for idx, ch in enumerate(target.chapters, start=1):
        anchor = f"#chapter-{idx}"
        if ch.source_path is None:
            continue
        p = Path(ch.source_path)
        mapping[p.as_posix()] = anchor
        mapping[p.name] = anchor
        mapping[p.resolve().as_posix()] = anchor
        if len(p.parts) >= 2:
            mapping["/".join(p.parts[-2:])] = anchor
    return mapping


def _resolve_chapter_anchor(
    href: str, base_dir: Path | None, chapter_map: dict[str, str]
) -> str | None:
    if not chapter_map:
        return None
    target_part = href.split("#", 1)[0].split("?", 1)[0].strip()
    if not target_part:
        return None
    normalized = target_part.replace("\\", "/")
    if normalized in chapter_map:
        return chapter_map[normalized]
    name = Path(normalized).name
    if name in chapter_map:
        return chapter_map[name]
    if base_dir is not None:
        resolved = (base_dir / normalized).resolve().as_posix()
        if resolved in chapter_map:
            return chapter_map[resolved]
    return None


def _render_math_html(
    raw: str, ast: MathNode | None, alt: str, *, block: bool
) -> str:
    tag = "div" if block else "span"
    aria = f' role="img" aria-label="{_esc(alt)}"' if alt.strip() else ""
    try:
        latex_mod = importlib.import_module("hyperfocused.parse.latex")
    except (ImportError, ModuleNotFoundError):
        latex_mod = None

    if latex_mod is not None and ast is not None:
        ast_to_html = getattr(latex_mod, "ast_to_html", None)
        if callable(ast_to_html):
            inner = str(ast_to_html(ast))
            cls = "math-block" if block else "math-inline"
            return f'<{tag} class="{cls}"{aria}>{inner}</{tag}>'

    cls = "math-block math-raw" if block else "math-inline math-raw"
    return f'<{tag} class="{cls}"{aria}><code>{_esc(raw)}</code></{tag}>'


def _embed_image_data_uri(
    src: str,
    *,
    base_dir: Path | None,
    project_root: Path | None,
) -> str | None:
    cleaned = src.strip()
    if not cleaned or "\x00" in cleaned:
        return None
    lower = cleaned.lower()
    if lower.startswith(("http://", "https://", "file:", "data:", "javascript:", "ftp://", "//")):
        return None

    candidate = Path(cleaned)
    if not candidate.is_absolute():
        if base_dir is not None:
            candidate = base_dir / cleaned
        elif project_root is not None:
            candidate = project_root / cleaned
        else:
            return None

    ext = candidate.suffix.lower()
    mime = _IMAGE_MIMES.get(ext)
    if mime is None:
        return None

    try:
        lst = os.lstat(candidate)
    except OSError:
        return None

    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
        return None

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None

    if project_root is not None:
        root_resolved = project_root.resolve()
        if not resolved.is_relative_to(root_resolved):
            return None

    try:
        raw_bytes = resolved.read_bytes()
    except OSError:
        return None

    if ext == ".svg":
        raw_bytes = sanitize_svg(raw_bytes)

    encoded = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _render_link(
    node: Link,
    *,
    base_dir: Path | None,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
) -> str:
    label = _render_inlines(
        node.inlines,
        base_dir=base_dir,
        project_root=project_root,
        chapter_map=chapter_map,
        callout_map=callout_map,
    )
    href = node.href.strip()
    title_attr = f' title="{_esc(node.title)}"' if node.title else ""

    if href.startswith("#") and node.kind != "file_uri":
        return f'<a href="{_esc(href)}"{title_attr}>{label}</a>'

    if node.kind == "relative_md" or (
        node.kind not in ("external", "file_uri")
        and href.split("#", 1)[0].lower().endswith(".md")
    ):
        chapter_anchor = _resolve_chapter_anchor(href, base_dir, chapter_map)
        if chapter_anchor is not None:
            return f'<a href="{_esc(chapter_anchor)}"{title_attr}>{label}</a>'
        return f'<span class="doc-ref"{title_attr}>{label}</span>'

    if node.kind in ("file_uri", "local_other") or href.lower().startswith("file:"):
        return f'<span class="doc-ref"{title_attr}>{label}</span>'

    parsed = urlparse(href)
    if parsed.scheme.lower() in _ALLOWED_LINK_SCHEMES:
        return f'<a href="{_esc(href)}" class="ext-link"{title_attr}>{label}</a>'

    return f'<span class="doc-ref"{title_attr}>{label}</span>'


def _render_inlines(
    inlines: Sequence[InlineNode],
    *,
    base_dir: Path | None,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
) -> str:
    parts: list[str] = []
    for node in inlines:
        if isinstance(node, Text):
            parts.append(_esc(node.text))
        elif isinstance(node, Strong):
            inner = _render_inlines(
                node.inlines,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            parts.append(f"<strong>{inner}</strong>")
        elif isinstance(node, Emph):
            inner = _render_inlines(
                node.inlines,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            parts.append(f"<em>{inner}</em>")
        elif isinstance(node, CodeSpan):
            parts.append(f"<code>{_esc(node.text)}</code>")
        elif isinstance(node, Link):
            parts.append(
                _render_link(
                    node,
                    base_dir=base_dir,
                    project_root=project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
            )
        elif isinstance(node, ImageInline):
            data_uri = _embed_image_data_uri(
                node.src, base_dir=base_dir, project_root=project_root
            )
            if data_uri is not None:
                parts.append(f'<img src="{_esc(data_uri)}" alt="{_esc(node.alt)}">')
            else:
                alt_txt = _esc(node.alt or "image")
                parts.append(f'<span class="img-omitted">[image omitted: {alt_txt}]</span>')
        elif isinstance(node, MathInline):
            parts.append(_render_math_html(node.raw, node.ast, node.alt, block=False))
        elif isinstance(node, LineBreak):
            parts.append(" " if node.soft else "<br>")
    return "".join(parts)


def _render_alert(
    block: Alert,
    *,
    base_dir: Path | None,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
) -> str:
    kind_upper = block.kind.strip().upper() or "NOTE"
    slug = _slug_kind(kind_upper)
    spec = callout_map.get(kind_upper)

    if spec is not None and spec.safety_triangle:
        icon_html = _SAFETY_TRIANGLE_SVG
    elif kind_upper == "NOTICE" or (spec is not None and spec.icon.strip().lower() in ("", "none")):
        icon_html = ""
    else:
        icon_html = _CALLOUT_INFO_SVG

    if block.title_inlines:
        title_html = _render_inlines(
            block.title_inlines,
            base_dir=base_dir,
            project_root=project_root,
            chapter_map=chapter_map,
            callout_map=callout_map,
        )
    elif spec is not None and spec.label:
        title_html = _esc(spec.label)
    else:
        title_html = _esc(kind_upper)

    body_html = _render_blocks(
        block.blocks,
        base_dir=base_dir,
        project_root=project_root,
        chapter_map=chapter_map,
        callout_map=callout_map,
    )
    sticky_cls = " callout-sticky" if (spec is not None and spec.sticky) else ""
    return (
        f'<aside class="callout callout-{slug}{sticky_cls}" role="note">'
        f'<div class="callout-title">{icon_html}<span>{title_html}</span></div>'
        f'<div class="callout-body">{body_html}</div>'
        "</aside>"
    )


def _render_table(
    block: Table,
    *,
    base_dir: Path | None,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
) -> str:
    size_cls = block.size_class if block.size_class in _VALID_TABLE_CLASSES else "normal"
    classes = [f"table-{size_cls}"]
    if block.is_short:
        classes.append("table-short")

    def _align_attr(idx: int) -> str:
        if idx < len(block.alignments):
            al = block.alignments[idx].strip().lower()
            if al in ("left", "center", "right"):
                return f' style="text-align: {al};"'
        return ""

    head_cells = []
    for idx, cell in enumerate(block.headers):
        inner = _render_inlines(
            cell,
            base_dir=base_dir,
            project_root=project_root,
            chapter_map=chapter_map,
            callout_map=callout_map,
        )
        head_cells.append(f"<th{_align_attr(idx)}>{inner}</th>")

    body_rows = []
    for row in block.rows:
        cells = []
        for idx, cell in enumerate(row):
            inner = _render_inlines(
                cell,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            cells.append(f"<td{_align_attr(idx)}>{inner}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    thead_html = f"<thead><tr>{''.join(head_cells)}</tr></thead>" if head_cells else ""
    tbody_html = f"<tbody>{''.join(body_rows)}</tbody>"
    return f'<table class="{" ".join(classes)}">{thead_html}{tbody_html}</table>'


def _render_blocks(
    blocks: Sequence[BlockNode],
    *,
    base_dir: Path | None,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
) -> str:
    out: list[str] = []
    for block in blocks:
        if isinstance(block, Heading):
            lvl = min(6, max(1, int(block.level)))
            inner = _render_inlines(
                block.inlines,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            out.append(f"<h{lvl}>{inner}</h{lvl}>")
        elif isinstance(block, Para):
            inner = _render_inlines(
                block.inlines,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            out.append(f"<p>{inner}</p>")
        elif isinstance(block, Alert):
            out.append(
                _render_alert(
                    block,
                    base_dir=base_dir,
                    project_root=project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
            )
        elif isinstance(block, ListBlock):
            tag = "ol" if block.ordered else "ul"
            start_attr = (
                f' start="{int(block.start)}"'
                if block.ordered and int(block.start) != 1
                else ""
            )
            items_html: list[str] = []
            for item in block.items:
                item_body = _render_blocks(
                    item.blocks,
                    base_dir=base_dir,
                    project_root=project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
                if item.checked is True:
                    items_html.append(
                        f'<li class="task-item">{_CHECKBOX_CHECKED_SVG}'
                        f'<div class="task-body">{item_body}</div></li>'
                    )
                elif item.checked is False:
                    items_html.append(
                        f'<li class="task-item">{_CHECKBOX_UNCHECKED_SVG}'
                        f'<div class="task-body">{item_body}</div></li>'
                    )
                else:
                    items_html.append(f"<li>{item_body}</li>")
            out.append(f"<{tag}{start_attr}>{''.join(items_html)}</{tag}>")
        elif isinstance(block, Table):
            out.append(
                _render_table(
                    block,
                    base_dir=base_dir,
                    project_root=project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
            )
        elif isinstance(block, Figure):
            data_uri = _embed_image_data_uri(
                block.src, base_dir=base_dir, project_root=project_root
            )
            cap_html = ""
            if block.caption_inlines:
                cap_inner = _render_inlines(
                    block.caption_inlines,
                    base_dir=base_dir,
                    project_root=project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
                cap_html = f"<figcaption>{cap_inner}</figcaption>"
            if data_uri is not None:
                media_html = f'<img src="{_esc(data_uri)}" alt="{_esc(block.alt)}">'
            else:
                alt_txt = _esc(block.alt or "image")
                media_html = f'<span class="img-omitted">[image omitted: {alt_txt}]</span>'
            out.append(f"<figure>{media_html}{cap_html}</figure>")
        elif isinstance(block, MathBlock):
            out.append(_render_math_html(block.raw, block.ast, block.alt, block=True))
        elif isinstance(block, CodeBlock):
            lang_cls = f' class="language-{_slug_kind(block.lang)}"' if block.lang else ""
            out.append(f'<pre class="code-block"><code{lang_cls}>{_esc(block.text)}</code></pre>')
        elif isinstance(block, MermaidBlock):
            if block.svg_bytes:
                sanitized = sanitize_svg(block.svg_bytes).decode("utf-8")
                sanitized = _XML_DECL_RE.sub("", sanitized)
                out.append(f'<div class="mermaid-diagram">{sanitized}</div>')
            else:
                out.append(
                    f'<pre class="code-block mermaid-raw"><code>{_esc(block.raw)}</code></pre>'
                )
        elif isinstance(block, ThematicBreak):
            out.append("<hr>")
        elif isinstance(block, ActivityBox):
            inner = _render_blocks(
                block.blocks,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            out.append(
                '<section class="activity-box">'
                f'<h2 class="activity-title">{_esc(block.title)}</h2>'
                f"{inner}"
                "</section>"
            )
    return "\n".join(out)


def _render_meta_dl(meta: dict[str, Any]) -> str:
    if not meta:
        return ""
    items = [
        f"<dt>{_esc(k)}:</dt><dd>{_esc(v)}</dd>"
        for k, v in meta.items()
        if str(v).strip()
    ]
    if not items:
        return ""
    return f'<dl class="doc-meta">{"".join(items)}</dl>'


def _render_document_section(
    doc: Document,
    *,
    section_cls: str,
    section_id: str,
    project_root: Path | None,
    chapter_map: dict[str, str],
    callout_map: dict[str, CalloutSpec],
    title_override: str = "",
) -> str:
    base_dir = doc.source_path.parent if doc.source_path is not None else project_root
    eff_title = title_override or doc.title
    id_attr = f' id="{_esc(section_id)}"' if section_id else ""
    parts: list[str] = [f'<section{id_attr} class="{_esc(section_cls)}">']
    if eff_title:
        heading_cls = ' class="chapter-heading"' if section_cls == "chapter" else ""
        display_title = _strip_toc_number(eff_title) if section_cls == "chapter" else eff_title
        parts.append(f"<h1{heading_cls}>{_esc(display_title)}</h1>")
    meta_html = _render_meta_dl(doc.meta)
    if meta_html:
        parts.append(meta_html)
    parts.append(
        _render_blocks(
            doc.blocks,
            base_dir=base_dir,
            project_root=project_root,
            chapter_map=chapter_map,
            callout_map=callout_map,
        )
    )
    if doc.nav_footer:
        links_html = " ".join(
            _render_link(
                lnk,
                base_dir=base_dir,
                project_root=project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
            )
            for lnk in doc.nav_footer
        )
        parts.append(f'<nav class="nav-footer">{links_html}</nav>')
    parts.append("</section>")
    return "\n".join(parts)


def emit_html(
    target: Document | Booklet,
    preset: Preset,
    opts: RenderOptions,
    *,
    fonts_dir: Path | None = None,
    alerts: Sequence[CalloutSpec] = (),
) -> str:
    """Emit self-contained, CSP-locked HTML5 for a Document or Booklet IR."""
    callout_map = _build_callout_map(preset, alerts)
    effective_alerts = list(callout_map.values())
    chapter_map = _build_chapter_map(target)
    lang = opts.lang_override.strip() or str(target.meta.get("lang", "en")) or "en"

    if isinstance(target, Booklet):
        doc_title = opts.title_override or target.title or "Untitled Booklet"
        doc_subtitle = opts.subtitle_override or target.subtitle
        doc_author = opts.author_override or str(target.meta.get("author", ""))
    else:
        doc_title = opts.title_override or target.title or "Untitled Document"
        doc_subtitle = opts.subtitle_override or str(target.meta.get("subtitle", ""))
        doc_author = opts.author_override or str(target.meta.get("author", ""))

    css = build_css(
        preset,
        opts,
        fonts_dir=fonts_dir,
        alerts=effective_alerts,
        header_title=doc_title,
        footer_left=doc_author or doc_subtitle,
    )

    body_parts: list[str] = []
    if isinstance(target, Booklet):
        sub_html = f'<p class="cover-subtitle">{_esc(doc_subtitle)}</p>' if doc_subtitle else ""
        intro_html = (
            f'<div class="cover-intro"><p>{_esc(target.intro_note)}</p></div>'
            if target.intro_note
            else ""
        )
        meta_html = _render_meta_dl(target.meta)
        body_parts.append(
            '<section class="cover-page">'
            f'<div><h1 class="cover-title">{_esc(doc_title)}</h1>{sub_html}{meta_html}</div>'
            f"{intro_html}"
            "</section>"
        )

        toc_items: list[str] = []
        for idx, ch in enumerate(target.chapters, start=1):
            clean_ch_title = _strip_toc_number(ch.title) or f"Chapter {idx}"
            toc_items.append(
                f'<li class="toc-item"><a href="#chapter-{idx}">'
                f'<span class="toc-num">{idx:02d}</span>'
                f'<span class="toc-title">{_esc(clean_ch_title)}</span>'
                "</a></li>"
            )
        body_parts.append(
            '<nav class="toc" aria-label="Table of Contents">'
            "<h1>Contents</h1>"
            f'<ol class="toc-list">{"".join(toc_items)}</ol>'
            "</nav>"
        )

        for idx, ch in enumerate(target.chapters, start=1):
            body_parts.append(
                _render_document_section(
                    ch,
                    section_cls="chapter",
                    section_id=f"chapter-{idx}",
                    project_root=opts.project_root,
                    chapter_map=chapter_map,
                    callout_map=callout_map,
                )
            )
    else:
        body_parts.append(
            _render_document_section(
                target,
                section_cls="document",
                section_id="",
                project_root=opts.project_root,
                chapter_map=chapter_map,
                callout_map=callout_map,
                title_override=opts.title_override,
            )
        )

    author_meta = (
        f'\n<meta name="author" content="{_esc(doc_author)}">' if doc_author else ""
    )
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{_esc(lang)}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"{CSP_META_TAG}\n"
        f"<title>{_esc(doc_title)}</title>"
        f"{author_meta}\n"
        f"<style>\n{css}\n</style>\n"
        "</head>\n"
        "<body>\n"
        f'{chr(10).join(body_parts)}\n'
        "</body>\n"
        "</html>\n"
    )


def _os_chrome_paths(platform_name: str, env: Mapping[str, str]) -> tuple[str, ...]:
    if platform_name == "darwin":
        return _DARWIN_CHROME_PATHS
    if platform_name.startswith("linux"):
        return _LINUX_CHROME_PATHS
    if platform_name == "win32":
        candidates: list[str] = []
        bases = (
            env.get("ProgramFiles") or env.get("PROGRAMFILES") or r"C:\Program Files",
            env.get("ProgramFiles(x86)") or env.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)",
            env.get("LocalAppData") or env.get("LOCALAPPDATA") or "",
        )
        for base in bases:
            cleaned = base.strip()
            if not cleaned:
                continue
            path = ntpath.join(cleaned, "Google", "Chrome", "Application", "chrome.exe")
            if path not in candidates:
                candidates.append(path)
        return tuple(candidates)
    return ()


def discover_chrome_binary(
    *,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    exists_fn: Callable[[str], bool] | None = None,
    platform: str | None = None,
) -> str | None:
    """Locate a Chrome/Chromium executable cross-platform."""
    proc_env = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    check_file = (
        (lambda p: os.path.isfile(p) and os.access(p, os.X_OK))
        if exists_fn is None
        else exists_fn
    )

    env_bin = proc_env.get("CHROME_BIN", "").strip()
    if env_bin:
        if check_file(env_bin):
            return env_bin
        found_env = which_fn(env_bin)
        if found_env:
            return found_env

    for candidate in _CHROME_PATH_NAMES:
        found = which_fn(candidate)
        if found:
            return found

    for path in _os_chrome_paths(plat, proc_env):
        if check_file(path):
            return path
    return None


def build_chrome_args(
    chrome_bin: str,
    html_file: Path,
    profile_dir: Path,
    out_pdf: Path,
    opts: RenderOptions,
) -> list[str]:
    """Construct the sandboxed headless Chrome CLI argument list."""
    args = [
        chrome_bin,
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--disable-extensions",
        "--disable-background-networking",
        "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 0.0.0.0",
        "--run-all-compositor-stages-before-draw",
        "--virtual-time-budget=5000",
        f"--user-data-dir={profile_dir}",
    ]
    if opts.generate_outlines:
        args.append("--generate-pdf-document-outline")
    if os.environ.get("HYPERFOCUSED_CHROME_NO_SANDBOX") == "1":
        args.append("--no-sandbox")
    args.extend(
        [
            f"--print-to-pdf={out_pdf.resolve()}",
            "--",
            Path(html_file).resolve().as_uri(),
        ]
    )
    return args


def _count_pdf_pages(pdf_path: Path) -> int:
    try:
        pypdf = importlib.import_module("pypdf")
    except (ImportError, ModuleNotFoundError):
        return 0
    errors: tuple[type[BaseException], ...] = (OSError, ValueError, KeyError, TypeError)
    pdf_err_mod = getattr(pypdf, "errors", None)
    pdf_read_err = getattr(pdf_err_mod, "PdfReadError", None)
    if isinstance(pdf_read_err, type) and issubclass(pdf_read_err, BaseException):
        errors = (*errors, pdf_read_err)
    try:
        reader = pypdf.PdfReader(str(pdf_path))
        return len(reader.pages)
    except errors:
        return 0


class ChromeBackend:
    """RenderBackend using sandboxed headless Chrome/Chromium print-to-PDF."""

    name = "chrome"

    def __init__(
        self,
        *,
        chrome_bin: str | None = None,
        fonts_dir: Path | None = None,
        alerts: Sequence[CalloutSpec] = (),
    ) -> None:
        self._chrome_bin = chrome_bin
        self._fonts_dir = fonts_dir
        self._alerts = tuple(alerts)

    def _resolve_binary(self) -> str | None:
        if self._chrome_bin is not None:
            return self._chrome_bin or None
        return discover_chrome_binary()

    def is_available(self) -> tuple[bool, str]:
        binary = self._resolve_binary()
        if not binary:
            return (
                False,
                "Chrome/Chromium binary not found (set CHROME_BIN or install Google Chrome/Chromium)",
            )
        return (True, binary)

    def render(
        self,
        target: Document | Booklet,
        preset: Preset,
        out_path: Path,
        opts: RenderOptions,
    ) -> RenderResult:
        pdf_std = validate_pdf_standard(opts.pdf_standard, self.name)
        binary = self._resolve_binary()
        if not binary:
            raise RuntimeError(
                "Chrome/Chromium binary not found (set CHROME_BIN or install Google Chrome/Chromium)"
            )

        out_pdf = Path(out_path)
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        html_doc = emit_html(
            target,
            preset,
            opts,
            fonts_dir=self._fonts_dir,
            alerts=self._alerts,
        )

        with tempfile.TemporaryDirectory(prefix="hf-chrome-") as tmpdir:
            tmp_path = Path(tmpdir)
            os.chmod(tmp_path, 0o700)
            profile_dir = tmp_path / "profile"
            profile_dir.mkdir(mode=0o700)
            html_file = tmp_path / "doc.html"
            html_file.write_text(html_doc, encoding="utf-8")

            argv = build_chrome_args(binary, html_file, profile_dir, out_pdf, opts)
            proc = subprocess.run(
                argv,
                shell=False,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )

        if proc.returncode != 0:
            raise RuntimeError(
                f"Chrome render failed with exit code {proc.returncode}: "
                f"{(proc.stderr or proc.stdout or '').strip()}"
            )
        if not out_pdf.is_file() or out_pdf.stat().st_size == 0:
            raise RuntimeError(f"Chrome did not produce a non-empty PDF at {out_pdf}")

        pages = _count_pdf_pages(out_pdf)
        return RenderResult(
            out_path=out_pdf,
            engine=self.name,
            pages=pages,
            pdf_standard=pdf_std,
            stderr=proc.stderr or "",
        )
