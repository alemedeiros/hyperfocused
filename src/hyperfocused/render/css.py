"""CSS Paged Media compiler for Chrome headless PDF rendering."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from hyperfocused.models import CalloutSpec
from hyperfocused.presets.schema import Preset, resolve_typography
from hyperfocused.render.backend import RenderOptions

# Exact 6 bundled static TTFs (no Faux Bold / Type 3 synthesis).
_BUNDLED_FONT_FACES: tuple[tuple[str, str, int, str], ...] = (
    ("Atkinson Hyperlegible Next", "AtkinsonHyperlegibleNext-Regular.ttf", 400, "normal"),
    ("Atkinson Hyperlegible Next", "AtkinsonHyperlegibleNext-Italic.ttf", 400, "italic"),
    ("Atkinson Hyperlegible Next", "AtkinsonHyperlegibleNext-Bold.ttf", 700, "normal"),
    ("Atkinson Hyperlegible Next", "AtkinsonHyperlegibleNext-BoldItalic.ttf", 700, "italic"),
    ("Atkinson Hyperlegible Mono", "AtkinsonHyperlegibleMono-Regular.ttf", 400, "normal"),
    ("Atkinson Hyperlegible Mono", "AtkinsonHyperlegibleMono-Bold.ttf", 700, "normal"),
)

_SAFE_COLOR_RE = re.compile(
    r"^(?:"
    r"#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}"
    r"|rgba?\(\s*[0-9.%\s,/]+\)"
    r"|hsla?\(\s*[0-9.%\s,/deg]+\)"
    r"|transparent|currentColor|inherit|none"
    r"|[a-zA-Z]{3,20}"
    r")$"
)

_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_PAGE_SIZES = {"a4": "A4", "letter": "Letter"}
_VALID_TEXT_ALIGNS = frozenset({"left", "right", "center", "justify", "start", "end"})
# Cross-platform proportional sans fallbacks ahead of monospace to avoid Type3 synthesis.
_SANS_FALLBACK = '"Noto Sans", "DejaVu Sans", "Liberation Sans", "Menlo", sans-serif'
_MONO_FALLBACK = '"Menlo", "DejaVu Sans Mono", "Liberation Mono", monospace'


def default_fonts_dir() -> Path:
    """Return the package directory holding the bundled static TTF fonts."""
    return Path(__file__).resolve().parent.parent / "assets" / "fonts"


def escape_css_str(value: str) -> str:
    """Escape a string for safe inclusion inside CSS double quotes and `<style>`."""
    out: list[str] = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "<":
            out.append("\\3c ")
        elif ch == ">":
            out.append("\\3e ")
        elif ch == "\n":
            out.append("\\a ")
        elif ch == "\r":
            out.append("\\d ")
        elif ch == "\u2028":
            out.append("\\2028 ")
        elif ch == "\u2029":
            out.append("\\2029 ")
        else:
            out.append(ch)
    return "".join(out)


def _safe_color(value: str, fallback: str) -> str:
    candidate = value.strip()
    if candidate and _SAFE_COLOR_RE.match(candidate):
        return candidate
    return fallback


def _palette_color(palette: dict[str, str], keys: tuple[str, ...], fallback: str) -> str:
    for key in keys:
        if key in palette:
            return _safe_color(palette[key], fallback)
    return fallback


def _slugify_kind(kind: str) -> str:
    slug = _SAFE_SLUG_RE.sub("-", kind.strip().lower()).strip("-")
    return slug or "note"


def _normalize_page_size(raw: str) -> str:
    key = raw.strip().lower()
    if key in _PAGE_SIZES:
        return _PAGE_SIZES[key]
    return "A4"


def build_font_face_css(fonts_dir: Path | None = None) -> str:
    """Emit `@font-face` rules for the 6 bundled static TTFs using `as_uri()`."""
    base_dir = Path(fonts_dir) if fonts_dir is not None else default_fonts_dir()
    rules: list[str] = []
    for family, filename, weight, style in _BUNDLED_FONT_FACES:
        font_uri = (base_dir / filename).resolve().as_uri()
        safe_uri = escape_css_str(font_uri)
        safe_family = escape_css_str(family)
        rules.append(
            "@font-face {\n"
            f'  font-family: "{safe_family}";\n'
            f'  src: url("{safe_uri}") format("truetype");\n'
            f"  font-weight: {weight};\n"
            f"  font-style: {style};\n"
            "  font-display: block;\n"
            "}"
        )
    return "\n".join(rules)


def _build_callout_css(alerts: Sequence[CalloutSpec]) -> str:
    rules: list[str] = []
    seen: set[str] = set()
    for spec in alerts:
        slug = _slugify_kind(spec.kind)
        if slug in seen:
            continue
        seen.add(slug)
        fg = _safe_color(spec.fg, "#111111")
        bg = _safe_color(spec.bg, "#f5f5f5")
        border = _safe_color(spec.border, "#666666")
        bw = max(0.5, float(spec.border_width_pt))
        lines = [
            f".callout-{slug} {{",
            f"  color: {fg};",
            f"  background-color: {bg};",
            f"  border-color: {border};",
            f"  border-left: {bw:g}pt solid {border};",
        ]
        if spec.sticky:
            lines.append("  break-after: avoid;")
            lines.append("  page-break-after: avoid;")
        lines.append("}")
        if spec.badge_fg or spec.badge_bg:
            badge_fg = _safe_color(spec.badge_fg, fg)
            badge_bg = _safe_color(spec.badge_bg, border)
            lines.append(
                f".callout-{slug} .callout-title {{\n"
                f"  color: {badge_fg};\n"
                f"  background-color: {badge_bg};\n"
                "}"
            )
        rules.append("\n".join(lines))
    return "\n".join(rules)


def build_css(
    preset: Preset,
    opts: RenderOptions,
    *,
    fonts_dir: Path | None = None,
    alerts: Sequence[CalloutSpec] = (),
    header_title: str = "",
    footer_left: str = "",
) -> str:
    """Compile complete CSS Paged Media stylesheet for a preset and options."""
    typo = resolve_typography(
        preset,
        medium=opts.medium,
        density=opts.density,
        large_print=opts.large_print,
    )
    pal = preset.palette
    ink = _palette_color(pal, ("ink", "fg", "text", "body_fg"), "#141414")
    muted = _palette_color(pal, ("muted", "subtle", "caption", "meta"), "#4A4A4A")
    accent = _palette_color(pal, ("accent", "primary", "brand", "link"), "#1B4D7E")
    rule_col = _palette_color(pal, ("rule", "border", "divider", "line"), "#CCCCCC")
    table_head_bg = _palette_color(
        pal, ("table_header_bg", "table_head_bg", "surface_alt", "surface"), "#EAEAEA"
    )
    table_head_fg = _palette_color(pal, ("table_header_fg", "table_head_fg", "ink"), ink)
    table_stripe_bg = _palette_color(
        pal, ("table_stripe_bg", "stripe_bg", "surface"), "#F7F7F7"
    )
    code_ink = _palette_color(pal, ("code_ink", "code_fg", "ink"), "#111111")
    code_bg = _palette_color(pal, ("code_bg", "code_surface", "surface"), "#F2F2F2")
    raw_page_bg = _palette_color(pal, ("page_bg", "bg", "paper", "background"), "#FFFFFF")

    if opts.medium == "print":
        page_bg = "#FFFFFF"
    elif preset.page.full_bleed_bg:
        page_bg = raw_page_bg
    else:
        page_bg = "#FFFFFF"

    page_size = _normalize_page_size(opts.page_size or preset.page.size)
    cover_min_h = "278mm" if page_size == "Letter" else "296mm"

    mt = max(0.0, float(preset.page.margin_top_mm))
    mr = max(0.0, float(preset.page.margin_right_mm))
    mb = max(0.0, float(preset.page.margin_bottom_mm))
    ml = max(0.0, float(preset.page.margin_left_mm))
    inner = float(preset.page.inner_gutter_mm)
    outer = float(preset.page.outer_gutter_mm)

    esc_header = escape_css_str(header_title)
    esc_footer_left = escape_css_str(footer_left)
    font_body = escape_css_str(typo.font_body)
    font_head = escape_css_str(typo.font_head)
    font_mono = escape_css_str(typo.font_mono)
    hyphens_css = "auto" if typo.hyphens else "none"
    text_align = typo.align.strip().lower()
    if text_align not in _VALID_TEXT_ALIGNS:
        text_align = "left"

    page_blocks = [
        f"""@page {{
  size: {page_size};
  margin: {mt:g}mm {mr:g}mm {mb:g}mm {ml:g}mm;
  background-color: {page_bg};
  @top-left {{
    content: "{esc_header}";
    font-family: "{font_body}", {_SANS_FALLBACK};
    font-size: 8pt;
    font-weight: 400;
    color: {muted};
    border-bottom: 0.5pt solid {rule_col};
    padding-bottom: 2mm;
    margin-bottom: 4mm;
  }}
  @top-right {{
    content: "";
    border-bottom: 0.5pt solid {rule_col};
    padding-bottom: 2mm;
    margin-bottom: 4mm;
  }}
  @bottom-left {{
    content: "{esc_footer_left}";
    font-family: "{font_body}", {_SANS_FALLBACK};
    font-size: 8pt;
    font-weight: 400;
    color: {muted};
    font-variant-numeric: tabular-nums;
  }}
  @bottom-right {{
    content: counter(page) " / " counter(pages);
    font-family: "{font_body}", {_SANS_FALLBACK};
    font-size: 8pt;
    font-weight: 400;
    color: {muted};
    font-variant-numeric: tabular-nums;
  }}
}}"""
    ]

    if inner > 0.0 or outer > 0.0:
        eff_inner = inner if inner > 0.0 else ml
        eff_outer = outer if outer > 0.0 else mr
        page_blocks.append(
            f"""@page :left {{
  margin-left: {eff_outer:g}mm;
  margin-right: {eff_inner:g}mm;
}}
@page :right {{
  margin-left: {eff_inner:g}mm;
  margin-right: {eff_outer:g}mm;
}}"""
        )

    page_blocks.append(
        """@page :first {
  @top-left { content: none; border-bottom: none; }
  @top-center { content: none; border-bottom: none; }
  @top-right { content: none; border-bottom: none; }
}
@page cover_page {
  margin: 0;
  @top-left { content: none; border-bottom: none; }
  @top-center { content: none; border-bottom: none; }
  @top-right { content: none; border-bottom: none; }
  @bottom-left { content: none; border-top: none; }
  @bottom-center { content: none; border-top: none; }
  @bottom-right { content: none; border-top: none; }
}"""
    )

    no_italics_css = ""
    if preset.editorial.no_italics:
        no_italics_css = "\nem, i {\n  font-style: normal;\n  font-weight: 700;\n}\n"
    math_var_style = "normal" if preset.editorial.no_italics else "italic"

    effective_alerts = list(alerts) if alerts else list(preset.callouts)
    callout_css = _build_callout_css(effective_alerts)
    font_face_css = build_font_face_css(fonts_dir)

    return f"""{font_face_css}

{chr(10).join(page_blocks)}

*, *::before, *::after {{
  box-sizing: border-box;
  -webkit-print-color-adjust: exact !important;
  print-color-adjust: exact !important;
}}

html, body {{
  margin: 0;
  padding: 0;
  background-color: {page_bg};
  color: {ink};
  font-family: "{font_body}", {_SANS_FALLBACK};
  font-size: {typo.base_pt:g}pt;
  font-weight: 400;
  line-height: {typo.lead:g};
  letter-spacing: {typo.letter_em:g}em;
  word-spacing: {typo.word_em:g}em;
  text-align: {text_align};
  hyphens: {hyphens_css};
  orphans: 3;
  widows: 3;
}}

strong, b {{
  font-weight: 700;
}}
{no_italics_css}
h1, h2, h3, h4, h5, h6 {{
  font-family: "{font_head}", {_SANS_FALLBACK};
  font-weight: 700;
  color: {ink};
  line-height: 1.2;
  break-after: avoid;
  page-break-after: avoid;
  margin-top: 1.2em;
  margin-bottom: 0.45em;
}}

h1 {{
  font-size: {typo.h1_pt:g}pt;
  border-bottom: 1.2pt solid {accent};
  padding-bottom: 2pt;
}}

h2 {{
  font-size: {typo.h2_pt:g}pt;
}}

h3 {{
  font-size: {typo.h3_pt:g}pt;
}}

h4, h5, h6 {{
  font-size: {typo.base_pt:g}pt;
}}

p {{
  margin: 0 0 {typo.paragraph_spacing_pt:g}pt 0;
  orphans: 3;
  widows: 3;
}}

ul, ol {{
  margin: 0 0 {typo.paragraph_spacing_pt:g}pt 0;
  padding-left: 1.4em;
}}

li {{
  margin-bottom: 2pt;
  orphans: 3;
  widows: 3;
}}

li.task-item {{
  list-style: none;
  margin-left: -1.2em;
  display: flex;
  align-items: flex-start;
  gap: 0.45em;
  break-inside: avoid;
  page-break-inside: avoid;
}}

.task-checkbox {{
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 0.85em;
  height: 0.85em;
  margin-top: calc((1em * {typo.lead:g} - 0.85em) / 2);
  color: {ink};
}}

.task-checkbox svg {{
  display: block;
  width: 100%;
  height: 100%;
}}

.task-body {{
  flex: 1 1 auto;
  min-width: 0;
}}

.task-body > p:first-child {{
  margin-top: 0;
}}

.task-body > :last-child {{
  margin-bottom: 0;
}}

a {{
  color: {accent};
  text-decoration: underline;
}}

.doc-ref {{
  font-weight: 700;
  color: {ink};
}}

hr {{
  border: none;
  border-top: 0.75pt solid {rule_col};
  margin: 10pt 0;
}}

.doc-meta {{
  margin: 0 0 12pt 0;
  padding: 6pt 8pt;
  border-left: 2pt solid {rule_col};
  font-size: 9pt;
  color: {muted};
}}

.doc-meta dt {{
  font-weight: 700;
  display: inline;
}}

.doc-meta dd {{
  display: inline;
  margin: 0 10pt 0 3pt;
}}

.cover-page {{
  page: cover_page;
  min-height: {cover_min_h};
  padding: 28mm 22mm 22mm 22mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  background-color: {page_bg};
  break-after: page;
  page-break-after: always;
}}

.cover-title {{
  font-size: {max(typo.h1_pt * 1.4, 28.0):g}pt;
  font-weight: 700;
  border-bottom: none;
  margin: 0 0 10pt 0;
}}

.cover-title::before {{
  display: none !important;
}}

.cover-subtitle {{
  font-size: {typo.h2_pt:g}pt;
  font-weight: 400;
  color: {muted};
  margin: 0 0 18pt 0;
}}

.cover-intro {{
  border-top: 1.5pt solid {accent};
  padding-top: 10pt;
  font-size: {typo.base_pt:g}pt;
}}

.toc {{
  break-after: page;
  page-break-after: always;
}}

.toc-list {{
  list-style: none;
  padding: 0;
  margin: 0;
}}

.toc-item {{
  margin: 0 0 5pt 0;
  border-bottom: 0.4pt solid {rule_col};
  padding-bottom: 3pt;
}}

.toc-item a {{
  text-decoration: none;
  color: {ink};
  display: flex;
  align-items: baseline;
  gap: 8pt;
}}

.toc-num {{
  font-family: "{font_mono}", {_MONO_FALLBACK};
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: {accent};
  min-width: 2.2em;
}}

.chapter {{
  break-before: page;
  page-break-before: always;
}}

code, pre, kbd, samp {{
  font-family: "{font_mono}", {_MONO_FALLBACK};
  font-synthesis: none;
  color: {code_ink};
  background-color: {code_bg};
}}

code {{
  font-size: 0.92em;
  font-weight: 400;
  padding: 0.5pt 2.5pt;
  border-radius: 2pt;
}}

pre.code-block {{
  padding: 7pt 9pt;
  border: 0.6pt solid {rule_col};
  border-radius: 2pt;
  margin: 0 0 {typo.paragraph_spacing_pt:g}pt 0;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 8.5pt;
  line-height: 1.38;
  break-inside: avoid;
  page-break-inside: avoid;
}}

pre.code-block code {{
  background: transparent;
  padding: 0;
  font-size: inherit;
}}

table {{
  width: 100%;
  border-collapse: collapse;
  margin: 0 0 {typo.paragraph_spacing_pt:g}pt 0;
  font-size: {typo.table_pt:g}pt;
  font-variant-numeric: tabular-nums;
}}

thead {{
  display: table-header-group;
}}

tfoot {{
  display: table-footer-group;
}}

tr {{
  break-inside: avoid;
  page-break-inside: avoid;
}}

th, td {{
  border: 0.5pt solid {rule_col};
  padding: 3.5pt 5pt;
  vertical-align: top;
  font-variant-numeric: tabular-nums;
}}

th {{
  background-color: {table_head_bg};
  color: {table_head_fg};
  font-weight: 700;
  text-align: left;
}}

tbody tr:nth-child(even) td {{
  background-color: {table_stripe_bg};
}}

.table-short {{
  break-inside: avoid;
  page-break-inside: avoid;
}}

.table-compact {{
  font-size: {typo.table_pt:g}pt;
}}

.table-med {{
  font-size: {max(typo.table_pt - 0.5, 7.5):g}pt;
}}

.table-wide {{
  font-size: {max(typo.table_pt - 1.2, 6.8):g}pt;
}}

.table-xwide {{
  font-size: {max(typo.table_pt - 2.0, 6.2):g}pt;
  word-break: break-word;
}}

.tabular-nums, .num {{
  font-variant-numeric: tabular-nums;
}}

figure {{
  margin: 8pt 0;
  padding: 0;
  break-inside: avoid;
  page-break-inside: avoid;
  text-align: center;
}}

figure img, figure svg {{
  max-width: 100%;
  max-height: {typo.fig_max_h_mm:g}mm;
  height: auto;
  display: block;
  margin: 0 auto;
}}

figcaption {{
  margin-top: 4pt;
  font-size: 8.5pt;
  color: {muted};
  text-align: center;
}}

.mermaid-diagram {{
  margin: 8pt 0;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}}

.mermaid-diagram svg {{
  max-width: 100%;
  max-height: {typo.fig_max_h_mm:g}mm;
  height: auto;
}}

.callout {{
  border: 0.75pt solid {rule_col};
  border-left: 3pt solid {accent};
  border-radius: 2pt;
  padding: 6pt 9pt;
  margin: 8pt 0;
  break-inside: avoid;
  page-break-inside: avoid;
}}

.callout-title {{
  display: flex;
  align-items: center;
  gap: 5pt;
  font-weight: 700;
  margin: 0 0 3pt 0;
  padding: 2pt 4pt;
}}

.callout-icon {{
  width: 11pt;
  height: 11pt;
  flex-shrink: 0;
}}

.callout-body > :last-child {{
  margin-bottom: 0;
}}

{callout_css}

.activity-box {{
  border: 1pt solid {accent};
  border-radius: 3pt;
  padding: 8pt 10pt;
  margin: 10pt 0;
  break-inside: avoid;
  page-break-inside: avoid;
}}

.activity-title {{
  margin-top: 0;
}}

.math-block {{
  display: block;
  margin: 8pt 0;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}}

.math-inline {{
  display: inline;
}}

.hf-ident {{
  font-style: {math_var_style};
}}

.hf-num,
.hf-sym,
.hf-math-text,
.hf-math-rm,
.hf-math-op {{
  font-style: normal;
}}

.hf-math-text {{
  font-family: inherit;
}}

.hf-math-bf {{
  font-weight: 700;
  font-style: normal;
}}

.hf-math-cal {{
  font-style: {math_var_style};
  font-family: serif;
}}

.hf-op {{
  padding: 0 0.16em;
  font-style: normal;
}}

.hf-math-op {{
  padding-right: 0.14em;
}}

.hf-accent {{
  display: inline;
  white-space: nowrap;
}}

.hf-accent-hat,
.hf-accent-bar,
.hf-accent-vec,
.hf-accent-tilde {{
  vertical-align: baseline;
}}

.hf-frac,
.math-frac {{
  display: inline-flex;
  flex-direction: column;
  align-items: stretch;
  vertical-align: middle;
  text-align: center;
  line-height: 1.1;
  white-space: nowrap;
  margin: 0 0.14em;
  padding: 0 0.08em;
}}

.hf-frac-num,
.math-num {{
  display: block;
  padding: 0 0.2em 0.1em 0.2em;
}}

.hf-frac-den,
.math-den {{
  display: block;
  border-top: 0.7pt solid currentColor;
  padding: 0.1em 0.2em 0 0.2em;
}}

.hf-sqrt,
.math-sqrt {{
  display: inline-flex;
  align-items: stretch;
  vertical-align: middle;
  white-space: nowrap;
}}

.hf-sqrt-idx {{
  font-size: 0.65em;
  line-height: 1;
  align-self: flex-start;
  margin-right: -0.18em;
  transform: translateY(-0.2em);
}}

.hf-sqrt-rad {{
  display: inline-flex;
  align-items: flex-start;
  font-size: 1.28em;
  line-height: 0.92;
  margin-right: -0.09em;
  transform: translateY(-0.07em);
}}

.hf-sqrt-body {{
  display: inline-block;
  border-top: 0.7pt solid currentColor;
  padding: 0.06em 0.16em 0 0.16em;
}}

.hf-script {{
  display: inline;
  white-space: nowrap;
}}

.hf-script > sub,
.hf-script > sup {{
  font-size: 0.72em;
  line-height: 0;
  position: relative;
  vertical-align: baseline;
  margin-left: 0.04em;
}}

.hf-script > sup {{
  top: -0.45em;
}}

.hf-script > sub {{
  bottom: -0.22em;
}}

.hf-bigop {{
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  gap: 0.18em;
}}

.hf-bigop-core {{
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  line-height: 1;
  text-align: center;
}}

.hf-bigop-sym {{
  font-size: 1.35em;
  line-height: 1;
}}

.hf-bigop-sup,
.hf-bigop-sub {{
  font-size: 0.68em;
  line-height: 1.05;
}}

.hf-bigop-body {{
  display: inline-flex;
  align-items: center;
}}

.hf-delim {{
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
}}

.hf-delim-l {{
  padding-right: 0.08em;
}}

.hf-delim-r {{
  padding-left: 0.08em;
}}

.hf-matrix {{
  display: inline-table;
  border-collapse: separate;
  border-spacing: 0;
  vertical-align: middle;
  margin: 0 0.35em;
  padding: 0.12em 0.28em;
}}

.hf-matrix-pmatrix {{
  border-left: 1.1pt solid currentColor;
  border-right: 1.1pt solid currentColor;
  border-radius: 0.5em / 50%;
}}

.hf-matrix-bmatrix {{
  border-left: 1.1pt solid currentColor;
  border-right: 1.1pt solid currentColor;
  position: relative;
}}

.hf-matrix-bmatrix::before,
.hf-matrix-bmatrix::after {{
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  width: 0.25em;
  border-top: 1.1pt solid currentColor;
  border-bottom: 1.1pt solid currentColor;
}}

.hf-matrix-bmatrix::before {{
  left: -0.5pt;
}}

.hf-matrix-bmatrix::after {{
  right: -0.5pt;
}}

.hf-matrix-row {{
  display: table-row;
}}

.hf-matrix-cell {{
  display: table-cell;
  padding: 0.12em 0.42em;
  text-align: center;
  vertical-align: middle;
}}

.hf-cases {{
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  gap: 0.16em;
  margin: 0 0.16em;
}}

.hf-cases-brace {{
  font-size: 2.2em;
  line-height: 0.9;
  font-weight: 400;
  padding-right: 0.06em;
}}

.hf-cases-rows {{
  display: inline-table;
  border-collapse: collapse;
}}

.hf-cases-row {{
  display: table-row;
}}

.hf-cases-expr,
.hf-cases-cond {{
  display: table-cell;
  padding: 0.1em 0.35em;
  text-align: left;
  vertical-align: middle;
}}

.hf-cases-expr {{
  padding-right: 0.85em;
}}

.math-matrix {{
  display: inline-table;
  border-collapse: collapse;
  vertical-align: middle;
}}

.math-matrix td {{
  border: none;
  padding: 1pt 4pt;
  text-align: center;
}}

.nav-footer {{
  margin-top: 14pt;
  padding-top: 6pt;
  border-top: 0.75pt solid {rule_col};
  display: flex;
  justify-content: space-between;
  font-size: 9pt;
}}

.img-omitted {{
  display: inline-block;
  padding: 2pt 5pt;
  border: 0.6pt dashed {rule_col};
  font-size: 8.5pt;
  color: {muted};
}}
"""
