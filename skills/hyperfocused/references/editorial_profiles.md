# Editorial Profiles, Accessibility Rules & Reviewer Checklists

Authoritative specification for all 8 built-in `hyperfocused` presets, quantitative contrast/spacing rules, safety signage, debunked myths, and manual reviewer checklists. All presets bundle SIL OFL 1.1 `Atkinson Hyperlegible Next` (body/headings) and `Atkinson Hyperlegible Mono` (code).

## 1. Quantitative Design Rules

- **WCAG 2.2 Contrast**: Relative luminance ratio `(L1 + 0.05) / (L2 + 0.05)`. Base minimums enforced by `hyperfocused audit-theme`: body/head/zebra/code `>= 7.0:1`, muted/accent/link/th/pill `>= 4.5:1`, non-text accent borders `>= 3.0:1`.
- **APCA-W3 (`0.0.98G-4g`)**: Perceptual lightness contrast `Lc` (dark-on-light positive, light-on-dark negative). Canonical base floors: body `Lc >= 90`, general text `Lc >= 60`, non-text borders `Lc >= 30`, `accessible-ear-first` body `>= 17.0:1` WCAG / `Lc >= 100`.
- **Galliussi Spacing Ratio**: Whenever `letter_em > 0`, `word_em >= 3.5 * letter_em` (verified by `qa/wcag.py:galliussi_ok` and `audit-theme`). In Typst, `word_em > 0` `MUST` emit `spacing: 100% + <word_em>em` (never bare `<word_em>em`, which replaces normal space width).
- **Medium & Ink Discipline**: `--medium print` removes tinted `full_bleed_bg` to save toner and prevent show-through; Typst `--medium print --ink-mode cmyk-k100` emits `cmyk(0%, 0%, 0%, 100%)` body ink.
- **No Faux Bold / Type 3 Fragmentation**: Chrome CSS pins `font-synthesis: none` on code blocks and restricts weights to bundled static `400`/`700` TTFs. Checkboxes render as vector boxes/SVG instead of missing Unicode glyphs.

## 2. Preset Matrix (All 8 Built-In Slugs)

Exact hex tokens and full overrides live in `src/hyperfocused/presets/profiles/<slug>.toml`; run `hyperfocused audit-theme` to inspect live pass/fail metrics.

| Preset Slug | Default Engine | Typography Baseline | Key Layout & Editorial Rules |
| --- | --- | --- | --- |
| `technical-guide` | `chrome` | `10.0pt` screen / `10.5pt` print, lead `1.44`, `#FFFFFF` bg, `#1E293B` ink, `#9B1C1C` accent | Dense engineering reference; `ban_audit_tokens = true` (`HF-L012` rejects `DEAD_LINK` / `UNVERIFIED_BLOCKED` in prose). |
| `workbench-howto` | `chrome` | `11.0pt`, lead `1.50`, `#FCFCFA` bg, `#18181B` ink, `#9A3412` accent, `#1E40AF` link | Asymmetric duplex gutters (`inner_gutter_mm = 22.0`, `outer_gutter_mm = 13.0`); `safety_standard = "ansi-z535.6"` tethered safety callouts. |
| `systems-monograph` | `chrome` (Typst ok) | `10.0pt`, lead `1.46`, `#FFFFFF` bg, `#0F172A` ink, `#1D4ED8` accent | Long-form analysis; `words_min = 450`, `words_max = 800`, `max_para_lines = 3`. |
| `dyslexia-zine` | `chrome` | Bundled Atkinson, left-aligned (ragged-right), generous leading & tracking obeying Galliussi `>= 3.5x` | Cognitive-ergonomics edition; `2–3` column tables (`max_table_cols_warn` warns `>= 4`); bold lead-in anchors on bullets `>= bold_anchor_min_words`. |
| `kids` | `chrome` | Bundled Atkinson, wide comfortable measure and spacing | Youth curiosity edition; `"Try It Yourself!"` `ActivityBox`; screened by `HF-L-KIDS-HAZARD` (`HF-L026`) for mains voltage, solder, blades, acid, bleach, lithium-ion puncture, or open flame. |
| `teens` | `chrome` | `11.0pt`, lead `1.50`, `measure 50–60ch`, `#FFFFFF` bg, `#18181B` ink, `#0F766E` / `#6D28D9` accents | `words_min = 450`, `words_max = 750`; requires `"How Do We Know?"` methodology section and `HOW-DO-WE-KNOW` callout. |
| `accessible-ear-first` | **`typst` (enforced, `ua-1`)** | `14.0pt` default (`12.0pt` compact, `18.0pt` large print), lead `1.62`, `measure 45–55ch`, `#FFFEFA` bg, `#111827` ink (`>= 17:1`, `Lc >= 100`), `#004E7C` accent | `heading_no_skip = true`, `no_italics = true`, `no_spatial_color_only = true`, `atvd_required = true`, `max_para_lines = 2`, `words_min = 400`, `words_max = 550`; `AUDIO-TACTILE` callout. |
| `executive-brief` | `chrome` | `10.5pt`, lead `1.45`, `#FFFFFF` bg, `#111827` ink, `#1E3A5F` accent | `words_max = 900`, `max_kpis = 4`, `max_matrix_dim = 4`, `max_pages_advisory = 2`. |

`large_print = true` cannot be combined with `density != "standard"` (enforced by `resolve_typography()`).

## 3. ANSI Z535.6 Safety Signage (`workbench-howto`)

Safety callouts `MUST` be **tethered directly before** the procedural step they guard (`sticky = true`, rendered with `break-after: avoid` in Chrome and `#block(sticky: true, breakable: false)` in Typst).

| Signal Word | Badge (fg / bg) | Body (fg / bg) | Border | Safety Triangle |
| --- | --- | --- | --- | --- |
| `DANGER` | `#FFFFFF` / `#B91C1C` (red) | `#18181B` / `#FEF2F2` | `#111827`, `1.5pt` | Yes |
| `WARNING` | `#FFFFFF` / `#C2410C` (orange) | `#18181B` / `#FFF7ED` | `#111827`, `1.5pt` | Yes |
| `CAUTION` | `#111827` / `#FACC15` (yellow) | `#18181B` / `#FEFCE8` | `#111827`, `1.5pt` | Yes |
| `NOTICE` | `#FFFFFF` / `#1D4ED8` (blue) | `#18181B` / `#EFF6FF` | `#111827`, `1.5pt` | **No (iconless)** |

Shared default GFM alerts (`NOTE`, `TIP`, `IMPORTANT`, `WARNING`, `CAUTION`, `DANGER`, `NOTICE`) live in `src/hyperfocused/presets/alerts.toml`; `workbench-howto` overrides the four safety alerts with the ANSI Z535.6 styling above.

## 4. Seductive Details & Visual Restraint

- **No decorative AI art in data spreads**: Extraneous generative illustrations inside quantitative tables, plots, or schematic comparisons degrade comprehension and transfer.
- **Opt-in `dual_figure` only**: Set `dual_figure = true` on a `[[curiosities]]` edition only when pairing a conceptually clarifying `<stem>_concept` image with an exact deterministic `<stem>_computed` plot (verified via `hyperfocused illustrate verify --dual-pair`).

## 5. W3C WAI Complex-Image ATVD (`accessible-ear-first`)

Every complex diagram, chart, or multi-part schematic in `accessible-ear-first` editions `MUST` include an `Audio-Tactile Visual Description` callout structured in three explicit parts (`HF-L010`):

1. **Overview** — One- to two-sentence summary of what the graphic represents and its main takeaway.
2. **Values** — Structured numeric/relational data (axis ranges, key points, categories, tolerances) readable without seeing the image.
3. **Presentation** — Brief spatial/visual encoding note describing series labels, line patterns, shapes, or layout order without relying on color alone.

Inline and block equations in Typst `ua-1` also require non-empty spoken `alt` text (`#math.equation(alt: "...", $...$)`).

## 6. Debunked Myths (Do Not Use or Recommend)

| Myth | Why It Is Excluded | Evidence-Backed Alternative |
| --- | --- | --- |
| `OpenDyslexic` font | Controlled studies show no consistent speed/accuracy advantage over clean humanist/grotesk sans fonts. | Bundled `Atkinson Hyperlegible Next` (distinct glyphs, open apertures, SIL OFL 1.1). |
| `Bionic Reading` (bold word prefixes) | No reliable reading speed or comprehension gain in independent controlled evaluations; adds visual noise. | Left-aligned (ragged-right) text, short lines, bold lead-in anchors on bullets, clear paragraph breaks. |
| `Irlen` tinted overlays | Lack robust clinical evidence for improving dyslexia reading outcomes; can degrade print contrast. | Neutral high-contrast `#FFFFFF` / warm off-white `#FFFEFA` backgrounds and proper WCAG/APCA contrast. |
| Naive `FKGL` targets | Flesch-Kincaid Grade Level penalizes accurate domain nouns and rewards choppy unnatural fragments. | Controlled sentence rhythm, explicit definitions, and human Dale-Chall / comprehension checks. |

## 7. Manual Reviewer Checklists (Outside CLI Mechanical Lint Scope)

`hyperfocused lint` enforces structural, leak, contrast, math, hazard-token, and heading rules (`HF-L001`–`HF-L028`). The following qualitative checks `MUST` be executed by a human or peer-review agent — do **not** assume a clean CLI exit code proves them:

### Dale-Chall & Readability Review
- [ ] Domain terms are introduced with concrete plain-language definitions on first use (do not dumb down accurate nouns to game `FKGL`).
- [ ] Sentences vary naturally without run-on multi-clause chains (review any `HF-L025` >40-word warnings).
- [ ] Pronoun antecedents stay unambiguous across paragraph boundaries.
- [ ] For `dyslexia-zine` and `accessible-ear-first`, each paragraph conveys one atomic idea and tables remain compact (`2–3` columns where feasible).

### Zero-Adjective Register Review (`technical-guide`, `workbench-howto`, `executive-brief`)
- [ ] Remove evaluative filler and promotional adjectives (*robust*, *seamless*, *powerful*, *cutting-edge*, *easy*, *obviously*).
- [ ] Replace vague qualifiers (*very hot*, *fast*, *small*) with measured values, units, and tolerances from `00..0N` specs.
- [ ] Use RFC 2119 verbs (`MUST`, `MUST NOT`, `SHOULD`) for normative constraints and imperative verbs for bench steps.

### Non-Condescending Youth Voice Review (`kids`, `teens`)
- [ ] Address readers directly with respect; zero baby talk, exclamation-mark spam, or patronizing slogans.
- [ ] In `kids`, explain *why* a safety limit exists and keep `"Try It Yourself!"` activities genuinely safe with adult supervision noted when appropriate.
- [ ] In `teens`, show evidence, uncertainty, and measurement limits transparently inside `"How Do We Know?"` instead of presenting simplified dogma.
