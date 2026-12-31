"""PDF structural, accessibility (PDF/UA-1), leak, colorspace, and PII auditor."""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import statistics
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from hyperfocused.manifest import ManifestError, find_manifest, load_manifest
from hyperfocused.models import AuditReport, ExitCode, Finding, ProjectManifest, Severity
from hyperfocused.presets.schema import Preset, PresetError, load_preset
from hyperfocused.qa.pii import ADVISORY_PII_RULES, scan_pii

MAX_RECURSION_DEPTH = 16
MAX_STREAM_BYTES = 16 * 1024 * 1024  # 16 MiB
logger = logging.getLogger(__name__)


def _pdf_parse_errors() -> tuple[type[BaseException], ...]:
    base: tuple[type[BaseException], ...] = (
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        OSError,
        struct.error,
        zlib.error,
        ET.ParseError,
    )
    try:
        from pypdf.errors import DependencyError, PyPdfError
    except ImportError:
        return base
    return (PyPdfError, DependencyError, *base)


_PDF_ERRORS = _pdf_parse_errors()

_PDF_HEADER_RE = re.compile(rb"%PDF-([12]\.[0-9])")
_ALERT_LEAK_RE = re.compile(r"\[!(?:NOTE|WARNING|TIP|IMPORTANT|CAUTION|DANGER|NOTICE)\]")
_ESCAPED_DOLLAR_LEAK_RE = re.compile(r"(?:R|US|CA|AU|NZ)?\\\$")
_MATH_LEAK_RE = re.compile(r"\$\$|\\frac\b|\\sqrt\b")
_MD_FENCE_LEAK_RE = re.compile(r"```")
_MD_TABLE_SEP_LEAK_RE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*\|[ \t:|-]+[ \t]*$", re.MULTILINE)
_MD_HEADING_LEAK_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+\S", re.MULTILINE)
_MD_IMAGE_LEAK_RE = re.compile(r"!\[")
_HTML_JS_LEAK_RE = re.compile(
    r"<(?:div|span|script)\b|\bundefined\b|\bNaN\b|\[object Object\]",
    re.IGNORECASE,
)
_NAV_BLEED_RE = re.compile(
    r"(?:previous\s+chapter|next\s+chapter|back\s+to\s+index|←\s*prev|next\s*→)",
    re.IGNORECASE,
)
_SRC_HEADING_RE = re.compile(r"^[ \t]{0,3}(#{1,2})[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(`+)((?:(?!\1).)+?)\1")
_SMART_TYPO_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u00a0": " ",
    }
)
_CS_TOKEN_RE = re.compile(rb"/(?:[^\s/<>\[\]()%]+)|[-+]?(?:\d+\.\d*|\.\d+|\d+)|[A-Za-z][A-Za-z0-9*]*")
_STD_14_FONTS = frozenset(
    {
        "Courier",
        "Courier-Bold",
        "Courier-Oblique",
        "Courier-BoldOblique",
        "Helvetica",
        "Helvetica-Bold",
        "Helvetica-Oblique",
        "Helvetica-BoldOblique",
        "Times-Roman",
        "Times-Bold",
        "Times-Italic",
        "Times-BoldItalic",
        "Symbol",
        "ZapfDingbats",
    }
)


def _normalize_pdf_title(value: Any) -> str:
    """Normalize PDF /Info /Title or XMP dc:title across None, str, list, and dict (PDF 2.0)."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        if "x-default" in value:
            norm = _normalize_pdf_title(value["x-default"])
            if norm:
                return norm
        for v in value.values():
            norm = _normalize_pdf_title(v)
            if norm:
                return norm
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            norm = _normalize_pdf_title(item)
            if norm:
                return norm
        return ""
    return str(value).strip()


PDFUA_NS = "http://www.aiim.org/pdfua/ns/id/"
DC_NS = "http://purl.org/dc/elements/1.1/"


def _split_clark_tag(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _extract_xmp_value(
    xmp_raw: bytes | str | None,
    local_name: str,
    *,
    namespace_uri: str | None = None,
) -> str:
    """Safely extract text for an XMP element/attribute, optionally filtered by namespace URI."""
    if not xmp_raw:
        return ""
    text = xmp_raw.decode("utf-8", errors="replace") if isinstance(xmp_raw, bytes) else str(xmp_raw)
    if not text.strip():
        return ""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return ""
    target_local = local_name.lower()
    target_ns = namespace_uri.lower() if namespace_uri else None
    for elem in root.iter():
        elem_ns, elem_local = _split_clark_tag(elem.tag)
        if elem_local.lower() == target_local and (target_ns is None or elem_ns.lower() == target_ns):
            if elem.text and elem.text.strip():
                return elem.text.strip()
            for child in elem.iter():
                if child is not elem and child.text and child.text.strip():
                    return child.text.strip()
        for attr_k, attr_v in elem.attrib.items():
            attr_ns, attr_local = _split_clark_tag(attr_k)
            if (
                attr_local.lower() == target_local
                and (target_ns is None or attr_ns.lower() == target_ns)
                and attr_v.strip()
            ):
                return attr_v.strip()
    return ""


def _resolve_obj(obj: Any) -> Any:
    try:
        return obj.get_object()
    except AttributeError:
        return obj


def _obj_key(obj: Any) -> tuple[int, int] | None:
    idnum = getattr(obj, "idnum", None)
    gen = getattr(obj, "generation", None)
    if isinstance(idnum, int) and isinstance(gen, int):
        return (idnum, gen)
    return None


def _is_embedded_font(font_dict: Any) -> bool:
    desc = font_dict.get("/FontDescriptor")
    if desc is not None:
        desc_obj = _resolve_obj(desc)
        if isinstance(desc_obj, dict) and any(
            k in desc_obj for k in ("/FontFile", "/FontFile2", "/FontFile3")
        ):
            return True
    descendants = font_dict.get("/DescendantFonts")
    if descendants is not None:
        desc_list = _resolve_obj(descendants)
        if isinstance(desc_list, list):
            for entry in desc_list:
                entry_obj = _resolve_obj(entry)
                if isinstance(entry_obj, dict) and _is_embedded_font(entry_obj):
                    return True
    return False


def _inspect_resources(
    resources: Any,
    *,
    page_visited_xobj: set[tuple[int, int]],
    global_stream_visited: set[tuple[int, int]],
    fonts_out: dict[str, dict[str, Any]],
    images_out: set[Any],
    page_images_out: set[Any],
    content_streams_out: list[bytes],
    stream_bytes_used: list[int],
    depth: int,
) -> None:
    if depth > MAX_RECURSION_DEPTH:
        return
    res = _resolve_obj(resources)
    if not isinstance(res, dict):
        return

    fonts = _resolve_obj(res.get("/Font"))
    if isinstance(fonts, dict):
        for fname, fref in fonts.items():
            fobj = _resolve_obj(fref)
            if not isinstance(fobj, dict):
                continue
            subtype = str(fobj.get("/Subtype", ""))
            base_font = str(fobj.get("/BaseFont", fname)).lstrip("/")
            key = f"{base_font}|{subtype}"
            if key not in fonts_out:
                fonts_out[key] = {
                    "name": base_font,
                    "subtype": subtype,
                    "embedded": _is_embedded_font(fobj),
                }

    xobjects = _resolve_obj(res.get("/XObject"))
    if isinstance(xobjects, dict):
        for xname, xref in xobjects.items():
            key = _obj_key(xref)
            if key is not None:
                if key in page_visited_xobj:
                    continue
                page_visited_xobj.add(key)
            xobj = _resolve_obj(xref)
            if xobj is None:
                continue
            subtype = str(xobj.get("/Subtype", "")) if hasattr(xobj, "get") else ""
            if subtype == "/Image":
                img_id = key if key is not None else (depth, str(xname))
                images_out.add(img_id)
                page_images_out.add(img_id)
            elif subtype == "/Form":
                should_read_stream = key is None or key not in global_stream_visited
                if key is not None:
                    global_stream_visited.add(key)
                if should_read_stream and stream_bytes_used[0] < MAX_STREAM_BYTES:
                    try:
                        data = xobj.get_data()
                        if isinstance(data, (bytes, bytearray)):
                            rem = MAX_STREAM_BYTES - stream_bytes_used[0]
                            clipped = bytes(data[:rem])
                            stream_bytes_used[0] += len(clipped)
                            content_streams_out.append(clipped)
                    except _PDF_ERRORS as exc:
                        logger.debug("Skipping unreadable Form XObject stream: %s", exc)
                nested_res = xobj.get("/Resources") if hasattr(xobj, "get") else None
                if nested_res is not None:
                    _inspect_resources(
                        nested_res,
                        page_visited_xobj=page_visited_xobj,
                        global_stream_visited=global_stream_visited,
                        fonts_out=fonts_out,
                        images_out=images_out,
                        page_images_out=page_images_out,
                        content_streams_out=content_streams_out,
                        stream_bytes_used=stream_bytes_used,
                        depth=depth + 1,
                    )


def _extract_colorspace_info(stream_bytes: bytes) -> dict[str, Any]:
    """Parse PDF content-stream color operators across RGB, CMYK, Gray, and cs/CS+scn/SCN."""
    colorspaces: set[str] = set()
    cmyk_samples: set[str] = set()
    rgb_count = 0
    cmyk_count = 0
    gray_count = 0
    scn_count = 0

    cs_nonstroke = "/DeviceGray"
    cs_stroke = "/DeviceGray"
    state_stack: list[tuple[str, str]] = []
    operands: list[bytes] = []

    for m in _CS_TOKEN_RE.finditer(stream_bytes):
        tok = m.group(0)
        if tok == b"q":
            state_stack.append((cs_nonstroke, cs_stroke))
            operands.clear()
        elif tok == b"Q":
            if state_stack:
                cs_nonstroke, cs_stroke = state_stack.pop()
            operands.clear()
        elif tok == b"cs":
            if operands and operands[-1].startswith(b"/"):
                cs_nonstroke = operands[-1].decode("ascii", errors="replace")
                colorspaces.add(cs_nonstroke.lstrip("/"))
            operands.clear()
        elif tok == b"CS":
            if operands and operands[-1].startswith(b"/"):
                cs_stroke = operands[-1].decode("ascii", errors="replace")
                colorspaces.add(cs_stroke.lstrip("/"))
            operands.clear()
        elif tok in (b"rg", b"RG"):
            if len(operands) >= 3:
                colorspaces.add("DeviceRGB")
                rgb_count += 1
            operands.clear()
        elif tok in (b"k", b"K"):
            if len(operands) >= 4:
                colorspaces.add("DeviceCMYK")
                cmyk_count += 1
                try:
                    c, mg, y, k = (float(x) for x in operands[-4:])
                    if c == 0.0 and mg == 0.0 and y == 0.0 and k >= 0.99:
                        cmyk_samples.add("K:100")
                    else:
                        cmyk_samples.add(
                            f"CMYK({round(c * 100)},{round(mg * 100)},"
                            f"{round(y * 100)},{round(k * 100)})"
                        )
                except ValueError:
                    pass
            operands.clear()
        elif tok in (b"g", b"G"):
            if len(operands) >= 1:
                colorspaces.add("DeviceGray")
                gray_count += 1
            operands.clear()
        elif tok in (b"scn", b"SCN", b"sc", b"SC"):
            num_ops = [o for o in operands if not o.startswith(b"/")]
            active_cs = cs_nonstroke if tok in (b"scn", b"sc") else cs_stroke
            colorspaces.add(active_cs.lstrip("/"))
            if len(num_ops) in (1, 3, 4):
                scn_count += 1
                if len(num_ops) == 4:
                    try:
                        c, mg, y, k = (float(x) for x in num_ops[-4:])
                        if c == 0.0 and mg == 0.0 and y == 0.0 and k >= 0.99:
                            cmyk_samples.add("K:100")
                    except ValueError:
                        pass
            operands.clear()
        elif tok.startswith(b"/") or tok[:1] in b"0123456789+-.":
            operands.append(tok)
            if len(operands) > 8:
                operands = operands[-8:]
        else:
            operands.clear()

    return {
        "colorspaces": sorted(colorspaces),
        "cmyk_samples": sorted(cmyk_samples),
        "rgb_ops": rgb_count,
        "cmyk_ops": cmyk_count,
        "gray_ops": gray_count,
        "scn_ops": scn_count,
    }


def _extract_source_code_leak_tokens(src_text: str) -> Counter[str]:
    """Count lowercased _HTML_JS_LEAK_RE matches inside fenced and inline code regions."""
    counts: Counter[str] = Counter()
    fence_char = ""
    fence_len = 0
    for line in src_text.splitlines():
        if fence_char:
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = ""
                fence_len = 0
            else:
                for m in _HTML_JS_LEAK_RE.finditer(line):
                    counts[m.group(0).lower()] += 1
            continue
        open_m = re.match(r"^[ \t]*(`{3,}|~{3,})(.*)$", line)
        if open_m and (open_m.group(1)[0] == "~" or "`" not in open_m.group(2)):
            marker = open_m.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            continue
        for code_m in _INLINE_CODE_RE.finditer(line):
            for tok_m in _HTML_JS_LEAK_RE.finditer(code_m.group(2)):
                counts[tok_m.group(0).lower()] += 1
    return counts


def _check_text_leaks(
    text: str,
    *,
    booklet: bool = False,
    path_label: str = "",
    allowed_html_tokens: Counter[str] | None = None,
) -> list[Finding]:
    """Scan extracted PDF text for raw Markdown, alert tokens, math, HTML/JS, and bleed."""
    findings: list[Finding] = []
    checks: list[tuple[str, re.Pattern[str], str]] = [
        ("HF-PDF-LEAK-ALERT", _ALERT_LEAK_RE, "Raw alert marker leaked into PDF text."),
        ("HF-PDF-LEAK-DOLLAR", _ESCAPED_DOLLAR_LEAK_RE, "Raw escaped currency token leaked."),
        ("HF-PDF-LEAK-MATH", _MATH_LEAK_RE, "Raw LaTeX/math syntax leaked into PDF text."),
        ("HF-PDF-LEAK-FENCE", _MD_FENCE_LEAK_RE, "Raw Markdown code fence leaked into PDF text."),
        ("HF-PDF-LEAK-TABLE", _MD_TABLE_SEP_LEAK_RE, "Raw Markdown table separator leaked."),
        ("HF-PDF-LEAK-HEADING", _MD_HEADING_LEAK_RE, "Raw Markdown heading leaked into PDF text."),
        ("HF-PDF-LEAK-IMAGE", _MD_IMAGE_LEAK_RE, "Raw Markdown image syntax leaked into PDF text."),
    ]
    for rule_id, pat, msg in checks:
        m = pat.search(text)
        if m:
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity=Severity.ERROR,
                    message=msg,
                    path=path_label,
                    context=m.group(0)[:80],
                )
            )
    remaining_html = Counter(allowed_html_tokens) if allowed_html_tokens else Counter()
    for m in _HTML_JS_LEAK_RE.finditer(text):
        tok = m.group(0).lower()
        if remaining_html[tok] > 0:
            remaining_html[tok] -= 1
            continue
        findings.append(
            Finding(
                rule_id="HF-PDF-LEAK-HTML",
                severity=Severity.ERROR,
                message="Raw HTML/JS artifact leaked into PDF text.",
                path=path_label,
                context=m.group(0)[:80],
            )
        )
        break
    if "\ufffd" in text:
        findings.append(
            Finding(
                rule_id="HF-PDF-LEAK-REPLACEMENT",
                severity=Severity.ERROR,
                message="Unicode replacement character U+FFFD found in PDF text.",
                path=path_label,
            )
        )
    if booklet:
        m = _NAV_BLEED_RE.search(text)
        if m:
            findings.append(
                Finding(
                    rule_id="HF-PDF-NAV-BLEED",
                    severity=Severity.WARNING,
                    message="Navigation footer bleed detected inside booklet PDF.",
                    path=path_label,
                    context=m.group(0)[:80],
                )
            )
    return findings


def _audit_orphan_pages(
    page_stats: list[dict[str, Any]],
    chapter_last_pages: set[int],
    *,
    booklet: bool = False,
    path_label: str = "",
) -> list[Finding]:
    """Chapter- and image-aware orphan page heuristic (soft-warn)."""
    total = len(page_stats)
    if total <= 1:
        return []
    findings: list[Finding] = []

    if total == 2:
        p1, p2 = page_stats[0], page_stats[1]
        if (
            p2["images"] == 0
            and p1["non_ws_chars"] > 0
            and p2["non_ws_chars"] < 0.12 * p1["non_ws_chars"]
            and p2["non_ws_chars"] < 120
        ):
            findings.append(
                Finding(
                    rule_id="HF-PDF-ORPHAN",
                    severity=Severity.WARNING,
                    message=(
                        f"Page 2 looks orphaned ({p2['non_ws_chars']} chars vs "
                        f"{p1['non_ws_chars']} on page 1, 0 images)."
                    ),
                    path=path_label,
                )
            )
        return findings

    # Exclude cover (page 1) and TOC pages from median
    body_counts = [
        p["non_ws_chars"]
        for p in page_stats[1:]
        if not p.get("is_toc", False) and p["non_ws_chars"] > 0
    ]
    if not body_counts:
        return []
    median_chars = statistics.median(body_counts)
    candidates = sorted(chapter_last_pages) if (booklet and chapter_last_pages) else [total]
    for page_num in candidates:
        if page_num <= 1 or page_num > total:
            continue
        p = page_stats[page_num - 1]
        if p["images"] > 0 or p.get("is_toc", False):
            continue
        if p["non_ws_chars"] < 120 and p["non_ws_chars"] < 0.15 * median_chars:
            findings.append(
                Finding(
                    rule_id="HF-PDF-ORPHAN",
                    severity=Severity.WARNING,
                    message=(
                        f"Page {page_num} may be orphaned ({p['non_ws_chars']} non-ws chars, "
                        f"median={median_chars:.0f}, 0 images)."
                    ),
                    path=path_label,
                )
            )
    return findings


def _normalize_heading(text: str) -> str:
    """Strip inline Markdown, code backticks, and leading numeric/chapter prefixes."""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Preserve literal chars (e.g. `_` in `8DgXu_BS`) inside inline code spans.
    parts: list[str] = []
    pos = 0
    for m in _INLINE_CODE_RE.finditer(s):
        parts.append(re.sub(r"[*_`~]+", "", s[pos : m.start()]))
        parts.append(m.group(2))
        pos = m.end()
    parts.append(re.sub(r"[*_`~]+", "", s[pos:]))
    s = "".join(parts)
    s = re.sub(
        r"^(?:chapter\s+\d+[:.\s-]+|\d+(?:\.\d+)*[:.)\s-]+)",
        "",
        s.strip(),
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", s).strip().lower()


def _parity_canonicalize(text: str) -> str:
    """Normalize quotes, NBSP, and PDF font-boundary spacing around punctuation."""
    s = text.lower().translate(_SMART_TYPO_TRANS)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([),.:;!?\]}])", r"\1", s)
    s = re.sub(r"([(\[{])\s+", r"\1", s)
    return s


def _extract_source_headings(src_text: str) -> list[str]:
    """Extract H1/H2 headings from Markdown source, ignoring fenced code blocks."""
    headings: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in src_text.splitlines():
        if fence_char:
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = ""
                fence_len = 0
            continue
        open_m = re.match(r"^[ \t]*(`{3,}|~{3,})", line)
        if open_m:
            marker = open_m.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            continue
        m = _SRC_HEADING_RE.match(line)
        if m:
            headings.append(m.group(2))
    return headings


def _count_and_collect_outlines(reader: Any) -> tuple[int, list[int]]:
    """Return (outline_count, sorted_top_level_chapter_start_pages_1idx)."""
    try:
        outline = reader.outline
    except _PDF_ERRORS as exc:
        logger.debug("Unable to read PDF outline: %s", exc)
        return 0, []
    count = 0
    pages: list[int] = []

    def _walk(items: Any, depth: int) -> None:
        nonlocal count
        if depth > MAX_RECURSION_DEPTH or not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, list):
                _walk(item, depth + 1)
            else:
                count += 1
                if depth == 0:
                    try:
                        pno = reader.get_destination_page_number(item)
                        if isinstance(pno, int) and pno >= 0:
                            pages.append(pno + 1)
                    except _PDF_ERRORS as exc:
                        logger.debug("Unable to resolve outline destination page: %s", exc)

    _walk(outline, 0)
    return count, sorted(set(pages))


def _probe_verapdf(pdf_path: Path, *, strict_external: bool) -> tuple[list[Finding], bool]:
    findings: list[Finding] = []
    verapdf_bin = shutil.which("verapdf")
    if verapdf_bin is None:
        sev = Severity.ERROR if strict_external else Severity.INFO
        findings.append(
            Finding(
                rule_id="HF-PDF-VERAPDF",
                severity=sev,
                message="Optional tool 'verapdf' not found on PATH.",
                path=str(pdf_path),
            )
        )
        return findings, strict_external
    try:
        proc = subprocess.run(
            [verapdf_bin, "--format", "json", str(pdf_path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        sev = Severity.ERROR if strict_external else Severity.WARNING
        findings.append(
            Finding(
                rule_id="HF-PDF-VERAPDF",
                severity=sev,
                message=f"verapdf execution failed: {exc}",
                path=str(pdf_path),
            )
        )
        return findings, strict_external
    if proc.returncode != 0:
        sev = Severity.ERROR if strict_external else Severity.WARNING
        findings.append(
            Finding(
                rule_id="HF-PDF-VERAPDF",
                severity=sev,
                message=f"verapdf exited with status {proc.returncode}.",
                path=str(pdf_path),
            )
        )
        return findings, strict_external
    return findings, False


def audit_pdf(
    pdf_path: Path,
    *,
    source_path: Path | None = None,
    preset: Preset | None = None,
    booklet: bool = False,
    require_ua1: bool = False,
    strict: bool = False,
    strict_external: bool = False,
    manifest: ProjectManifest | None = None,
) -> AuditReport:
    """Audit a rendered PDF using pypdf(strict=True) plus UA-1, leak, colorspace, and PII checks."""
    del preset  # reserved for future preset-specific assertions
    label = str(pdf_path)
    findings: list[Finding] = []
    external_failed = False

    if not pdf_path.is_file():
        return AuditReport(
            tool="audit-pdf",
            ok=False,
            findings=[
                Finding(
                    rule_id="HF-PDF-MISSING",
                    severity=Severity.ERROR,
                    message=f"PDF file not found: {pdf_path}",
                    path=label,
                )
            ],
        )

    try:
        import pypdf
    except ImportError as exc:
        raise ImportError(
            "pypdf is required for audit-pdf (install hyperfocused[pdf] or pypdf)"
        ) from exc

    header_bytes = pdf_path.read_bytes()[:1024]
    header_m = _PDF_HEADER_RE.search(header_bytes)
    pdf_version = header_m.group(1).decode("ascii") if header_m else ""
    if not pdf_version:
        findings.append(
            Finding(
                rule_id="HF-PDF-HEADER",
                severity=Severity.ERROR,
                message="Invalid or missing PDF header version (%PDF-1.x / %PDF-2.0).",
                path=label,
            )
        )

    try:
        reader = pypdf.PdfReader(str(pdf_path), strict=True)
    except _PDF_ERRORS as exc:
        return AuditReport(
            tool="audit-pdf",
            ok=False,
            findings=[
                Finding(
                    rule_id="HF-PDF-INVALID",
                    severity=Severity.ERROR,
                    message=f"Failed to parse PDF with strict=True: {exc}",
                    path=label,
                )
            ],
            metrics={"pdf_version": pdf_version},
        )

    num_pages = len(reader.pages)
    if num_pages <= 0:
        findings.append(
            Finding(
                rule_id="HF-PDF-PAGES",
                severity=Severity.ERROR,
                message="PDF has zero pages.",
                path=label,
            )
        )

    root = _resolve_obj(reader.trailer.get("/Root")) if hasattr(reader, "trailer") else {}
    if not isinstance(root, dict):
        root = {}

    # Info & XMP metadata
    info_raw = reader.metadata or {}
    info_title = _normalize_pdf_title(info_raw.get("/Title") if hasattr(info_raw, "get") else None)
    try:
        xmp_obj = getattr(reader, "xmp_metadata", None)
    except _PDF_ERRORS as exc:
        logger.debug("Unable to parse XMP metadata object: %s", exc)
        xmp_obj = None
    xmp_title = _normalize_pdf_title(getattr(xmp_obj, "dc_title", None)) if xmp_obj else ""
    xmp_stream_bytes = b""
    meta_ref = root.get("/Metadata")
    if meta_ref is not None:
        meta_obj = _resolve_obj(meta_ref)
        try:
            xmp_stream_bytes = bytes(meta_obj.get_data()[:MAX_STREAM_BYTES])
        except _PDF_ERRORS as exc:
            logger.debug("Unable to read raw XMP metadata stream: %s", exc)
    if not xmp_title and xmp_stream_bytes:
        xmp_title = _extract_xmp_value(xmp_stream_bytes, "title", namespace_uri=DC_NS)
    title = info_title or xmp_title

    lang = str(root.get("/Lang", "")).strip() if "/Lang" in root else ""
    vp = _resolve_obj(root.get("/ViewerPreferences"))
    display_doc_title = bool(isinstance(vp, dict) and vp.get("/DisplayDocTitle"))
    mark_info = _resolve_obj(root.get("/MarkInfo"))
    marked = bool(isinstance(mark_info, dict) and mark_info.get("/Marked"))
    has_struct_tree = "/StructTreeRoot" in root
    pdfuaid_part = _extract_xmp_value(xmp_stream_bytes, "part", namespace_uri=PDFUA_NS)
    outline_count, chapter_starts = _count_and_collect_outlines(reader)

    # Walk pages: fonts, images, annotations, text, content streams
    global_stream_visited: set[tuple[int, int]] = set()
    fonts_out: dict[str, dict[str, Any]] = {}
    images_out: set[Any] = set()
    content_streams: list[bytes] = []
    stream_bytes_used = [0]
    page_texts: list[str] = []
    page_stats: list[dict[str, Any]] = []
    link_uris: list[str] = []

    for idx, page in enumerate(reader.pages, start=1):
        page_visited_xobj: set[tuple[int, int]] = set()
        page_images_out: set[Any] = set()
        resources = page.get("/Resources")
        if resources is not None:
            _inspect_resources(
                resources,
                page_visited_xobj=page_visited_xobj,
                global_stream_visited=global_stream_visited,
                fonts_out=fonts_out,
                images_out=images_out,
                page_images_out=page_images_out,
                content_streams_out=content_streams,
                stream_bytes_used=stream_bytes_used,
                depth=0,
            )
        page_images = len(page_images_out)

        if stream_bytes_used[0] < MAX_STREAM_BYTES:
            try:
                contents = page.get_contents()
                if contents is not None:
                    data = contents.get_data()
                    rem = MAX_STREAM_BYTES - stream_bytes_used[0]
                    clipped = bytes(data[:rem])
                    stream_bytes_used[0] += len(clipped)
                    content_streams.append(clipped)
            except _PDF_ERRORS as exc:
                logger.debug("Skipping unreadable page content stream on page %d: %s", idx, exc)

        try:
            text = page.extract_text() or ""
        except _PDF_ERRORS as exc:
            logger.debug("Text extraction failed on page %d: %s", idx, exc)
            text = ""
        page_texts.append(text)
        non_ws = len(re.sub(r"\s+", "", text))
        is_toc = idx <= 4 and bool(re.search(r"\b(?:table of contents|contents)\b", text, re.IGNORECASE))
        page_stats.append({"page": idx, "non_ws_chars": non_ws, "images": page_images, "is_toc": is_toc})

        annots = _resolve_obj(page.get("/Annots"))
        if isinstance(annots, list):
            for annot_ref in annots:
                annot = _resolve_obj(annot_ref)
                if not isinstance(annot, dict):
                    continue
                if str(annot.get("/Subtype", "")) != "/Link":
                    continue
                action = _resolve_obj(annot.get("/A"))
                if isinstance(action, dict) and "/URI" in action:
                    uri = str(action["/URI"])
                    link_uris.append(uri)
                    uri_lower = uri.lower()
                    if uri_lower.startswith("file:"):
                        findings.append(
                            Finding(
                                rule_id="HF-PDF-LINK",
                                severity=Severity.ERROR,
                                message=f"Forbidden file:// URI annotation on page {idx}.",
                                path=label,
                                context=uri[:120],
                            )
                        )
                    elif booklet and re.search(r"\.md(?:[#?]|$)", uri_lower):
                        findings.append(
                            Finding(
                                rule_id="HF-PDF-LINK",
                                severity=Severity.ERROR,
                                message=f"Unresolved .md link annotation in booklet on page {idx}.",
                                path=label,
                                context=uri[:120],
                            )
                        )

    full_text = "\n".join(page_texts)

    # Font checks
    type3_fonts: list[str] = []
    unembedded_fonts: list[str] = []
    for finfo in fonts_out.values():
        if finfo["subtype"] == "/Type3":
            type3_fonts.append(finfo["name"])
            findings.append(
                Finding(
                    rule_id="HF-PDF-FONT-TYPE3",
                    severity=Severity.WARNING,
                    message=f"Type3 font detected (possible glyph fragmentation): {finfo['name']}.",
                    path=label,
                )
            )
        elif not finfo["embedded"] and finfo["name"] not in _STD_14_FONTS:
            unembedded_fonts.append(finfo["name"])
            findings.append(
                Finding(
                    rule_id="HF-PDF-FONT-EMBED",
                    severity=Severity.WARNING,
                    message=f"Non-embedded font detected: {finfo['name']} ({finfo['subtype']}).",
                    path=label,
                )
            )

    # Load optional --source Markdown once for code-block allowlisting and H1/H2 parity
    src_text: str | None = None
    if source_path is not None:
        try:
            if source_path.is_file():
                src_text = source_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.debug("Unable to read source Markdown %s: %s", source_path, exc)

    allowed_html_tokens = (
        _extract_source_code_leak_tokens(src_text) if src_text is not None else None
    )

    # Leak regexes
    findings.extend(
        _check_text_leaks(
            full_text,
            booklet=booklet,
            path_label=label,
            allowed_html_tokens=allowed_html_tokens,
        )
    )

    # PII scan on text + /Info + XMP + URIs
    extra_pii: list[re.Pattern[str]] = []
    if manifest is not None:
        for pat_str in manifest.lint.get("extra_pii_patterns", []):
            try:
                extra_pii.append(re.compile(str(pat_str)))
            except re.error:
                continue
    pii_sources = [
        ("text", full_text),
        (
            "info",
            "\n".join(f"{k}: {_normalize_pdf_title(v)}" for k, v in info_raw.items())
            if hasattr(info_raw, "items")
            else "",
        ),
        ("xmp", xmp_stream_bytes.decode("utf-8", errors="replace") if xmp_stream_bytes else ""),
        ("uris", "\n".join(link_uris)),
    ]
    for src_name, payload in pii_sources:
        if not payload:
            continue
        for match in scan_pii(payload, extra_patterns=extra_pii):
            findings.append(
                Finding(
                    rule_id="HF-PDF-PII",
                    severity=(
                        Severity.WARNING
                        if match.rule_id in ADVISORY_PII_RULES
                        else Severity.ERROR
                    ),
                    message=f"PII/secret/path leak in PDF {src_name} ({match.rule_id}).",
                    path=label,
                    line=match.line,
                    context=match.rule_id,
                )
            )

    # PDF/UA-1 hard tier
    if require_ua1:
        if pdfuaid_part != "1":
            findings.append(
                Finding(
                    rule_id="HF-PDF-UA1",
                    severity=Severity.ERROR,
                    message=f"Missing or invalid pdfuaid:part in XMP (found {pdfuaid_part!r}, expected '1').",
                    path=label,
                )
            )
        if not marked:
            findings.append(
                Finding(
                    rule_id="HF-PDF-UA1",
                    severity=Severity.ERROR,
                    message="PDF/UA-1 requires /MarkInfo/Marked == True.",
                    path=label,
                )
            )
        if not has_struct_tree:
            findings.append(
                Finding(
                    rule_id="HF-PDF-UA1",
                    severity=Severity.ERROR,
                    message="PDF/UA-1 requires /StructTreeRoot.",
                    path=label,
                )
            )
        if not display_doc_title:
            findings.append(
                Finding(
                    rule_id="HF-PDF-UA1",
                    severity=Severity.ERROR,
                    message="PDF/UA-1 requires /ViewerPreferences/DisplayDocTitle == True.",
                    path=label,
                )
            )
        if not lang:
            findings.append(
                Finding(
                    rule_id="HF-PDF-UA1",
                    severity=Severity.ERROR,
                    message="PDF/UA-1 requires /Lang in catalog.",
                    path=label,
                )
            )

    # Multi-colorspace extraction across page & Form XObject streams
    combined_cs: set[str] = set()
    combined_cmyk: set[str] = set()
    for st in content_streams:
        cs_info = _extract_colorspace_info(st)
        combined_cs.update(cs_info["colorspaces"])
        combined_cmyk.update(cs_info["cmyk_samples"])

    # Chapter/image-aware orphan heuristic
    chapter_last_pages: set[int] = set()
    if booklet and chapter_starts:
        for i, start_p in enumerate(chapter_starts):
            if i + 1 < len(chapter_starts):
                end_p = chapter_starts[i + 1] - 1
            else:
                end_p = num_pages
            if end_p >= start_p:
                chapter_last_pages.add(end_p)
    findings.extend(
        _audit_orphan_pages(page_stats, chapter_last_pages, booklet=booklet, path_label=label)
    )

    # Optional --source H1/H2 parity check
    if src_text is not None:
        pdf_norm = _parity_canonicalize(full_text)
        for raw_heading in _extract_source_headings(src_text):
            norm_h = _parity_canonicalize(_normalize_heading(raw_heading))
            if norm_h and norm_h not in pdf_norm:
                findings.append(
                    Finding(
                        rule_id="HF-PDF-PARITY",
                        severity=Severity.WARNING,
                        message=f"Source heading not found in extracted PDF text: {raw_heading.strip()!r}.",
                        path=label,
                    )
                )

    # Optional verapdf probe
    if require_ua1 or strict_external:
        vera_findings, external_failed = _probe_verapdf(pdf_path, strict_external=strict_external)
        findings.extend(vera_findings)

    has_error = any(f.severity == Severity.ERROR for f in findings)
    has_warning = any(f.severity == Severity.WARNING for f in findings)
    ok = not has_error and not (strict and has_warning) and not external_failed

    metrics: dict[str, Any] = {
        "pdf_version": pdf_version,
        "pages": num_pages,
        "title": title,
        "lang": lang,
        "display_doc_title": display_doc_title,
        "marked": marked,
        "has_struct_tree": has_struct_tree,
        "pdfuaid_part": pdfuaid_part,
        "outline_count": outline_count,
        "unique_images": len(images_out),
        "font_count": len(fonts_out),
        "type3_fonts": type3_fonts,
        "unembedded_fonts": unembedded_fonts,
        "colorspaces": sorted(combined_cs),
        "cmyk_samples": sorted(combined_cmyk),
        "stream_bytes_inspected": stream_bytes_used[0],
        "external_failed": external_failed,
    }
    return AuditReport(tool="audit-pdf", ok=ok, findings=findings, metrics=metrics)


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "audit-pdf",
        help="Audit rendered PDF files for validity, PDF/UA-1, leaks, colorspaces, and PII.",
    )
    parser.add_argument("pdfs", nargs="+", help="PDF file path(s) to audit.")
    parser.add_argument("--source", default="", help="Optional source Markdown path for H1/H2 parity.")
    parser.add_argument("--preset", default="", help="Optional preset slug.")
    parser.add_argument("--booklet", action="store_true", help="Enable booklet-specific checks.")
    parser.add_argument(
        "--require-ua1",
        action="store_true",
        help="Enforce PDF/UA-1 hard accessibility checks.",
    )
    parser.add_argument("--strict", action="store_true", help="Treat warnings as failures.")
    parser.add_argument(
        "--strict-external",
        action="store_true",
        help="Exit 4 if verapdf is missing or returns non-zero.",
    )
    parser.add_argument(
        "--manifest",
        default=argparse.SUPPRESS,
        help="Path to hyperfocused.toml manifest.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def run(args: argparse.Namespace) -> int:
    emit_json = bool(getattr(args, "json", False))
    manifest_arg = getattr(args, "manifest", None)
    manifest: ProjectManifest | None = None
    try:
        if manifest_arg:
            manifest = load_manifest(Path(manifest_arg))
        else:
            discovered = find_manifest(Path(args.pdfs[0]))
            if discovered is not None:
                manifest = load_manifest(discovered)
    except ManifestError as exc:
        sys.stderr.write(f"hyperfocused audit-pdf: {exc}\n")
        return int(ExitCode.USAGE)

    preset: Preset | None = None
    if args.preset:
        try:
            profiles_dir = manifest.root_dir / manifest.profiles_dir if manifest else None
            preset = load_preset(args.preset, profiles_dir=profiles_dir)
        except PresetError as exc:
            sys.stderr.write(f"hyperfocused audit-pdf: {exc}\n")
            return int(ExitCode.USAGE)

    source_path = Path(args.source) if args.source else None
    all_findings: list[Finding] = []
    reports: list[dict[str, Any]] = []
    all_ok = True
    any_external_fail = False

    for raw_pdf in args.pdfs:
        pdf_path = Path(raw_pdf)
        try:
            report = audit_pdf(
                pdf_path,
                source_path=source_path,
                preset=preset,
                booklet=args.booklet,
                require_ua1=args.require_ua1,
                strict=args.strict,
                strict_external=args.strict_external,
                manifest=manifest,
            )
        except ImportError as exc:
            sys.stderr.write(f"hyperfocused audit-pdf: {exc}\n")
            return int(ExitCode.MISSING_DEP)
        all_findings.extend(report.findings)
        reports.append(report.to_dict())
        if report.metrics.get("external_failed"):
            any_external_fail = True
        if not report.ok:
            all_ok = False

    if emit_json:
        print(
            json.dumps(
                {
                    "tool": "audit-pdf",
                    "ok": all_ok,
                    "findings": [f.to_dict() for f in all_findings],
                    "files": reports,
                },
                indent=2,
            )
        )
    elif not getattr(args, "quiet", False):
        for f in all_findings:
            print(f"[{f.severity.value.upper()}] {f.rule_id} {f.path}: {f.message}")
        if not all_findings:
            print(f"audit-pdf: OK ({len(args.pdfs)} file(s) checked)")

    if any_external_fail:
        return int(ExitCode.EXTERNAL_FAIL)
    return int(ExitCode.OK if all_ok else ExitCode.FAIL)
