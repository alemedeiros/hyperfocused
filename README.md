# `hyperfocused`

Standalone Python CLI and optional Antigravity plugin for researching, verifying, illustrating, rendering, auditing, and publishing multi-audience technical guides, workbench how-tos, and curiosity booklets.

## Features

- **4 modular Antigravity skills** (`hyperfocused`, `hyperfocused-curiosities`, `hyperfocused-illustrate`, `hyperfocused-publish`) with role briefs inside `skills/*/references/roles/`, covering corpus audit & re-organization (`research_spine.md`) and 3-mode illustrations (deterministic SVG/matplotlib, live UI/app screenshots, opt-in generative concept art).
- **9 lazy-loaded CLI subcommands** covering project scaffolding, runtime diagnostics, IR/PII/link linting, WCAG/APCA theme auditing, Chrome & Typst rendering, PDF/UA-1 auditing, SSRF-safe URL probing, sanitized illustration workflows, and atomic publishing.
- **8 evidence-based editorial presets** with bundled SIL OFL 1.1 `Atkinson Hyperlegible Next` and `Atkinson Hyperlegible Mono` static TTF fonts.
- **Dual-engine rendering**: sandboxed Chrome CSS Paged Media (default) and Typst PDF/UA-1 (`--pdf-standard ua-1`, mandatory for `accessible-ear-first`).

## Install

Install the standalone CLI with `uv` or `pip`:

```bash
uv tool install .
# or: pip install .
```

Optionally clone into Antigravity's plugins directory:

```bash
git clone https://github.com/alemedeiros/hyperfocused.git ~/.gemini/config/plugins/hyperfocused
```

Run `./bin/hyperfocused doctor` (or `hyperfocused doctor` when installed) to verify runtime tools and font checksums.

### Optional External Tools

Core CLI inspection uses Python `>= 3.11`, `markdown-it-py`, and `pypdf`. Optional tools unlock extra rendering and audit capabilities:

- **Google Chrome / Chromium** — Default CSS Paged Media PDF renderer (`CHROME_BIN` override supported).
- **Typst `>= 0.14.2`** — PDF/UA-1 renderer required for `accessible-ear-first` (`TYPST_BIN` override supported).
- **`rsvg-convert`** — Required for `hyperfocused illustrate svg2png` (receives sanitized SVG over stdin).
- **`verapdf`** — Optional external PDF/UA conformance verifier invoked by `audit-pdf` (`--strict-external` requires it).
- **`vale`** — Optional prose linter integrated as `HF-L028` inside `lint`.
- **`mmdc`** (Mermaid CLI) — Optional fallback renderer for Mermaid blocks not mapped in `[mermaid_map]`.

## CLI Reference (9 Subcommands)

All commands run via `./bin/hyperfocused` (or `hyperfocused` when installed) and support global flags `--version`, `--json`, `--manifest`, `-q/--quiet`, and `-v/--verbose`. Run `hyperfocused <cmd> --help` for full option lists.

| Subcommand | Purpose |
| --- | --- |
| `init [dir]` | Scaffold `hyperfocused.toml`, starter `docs/guide.md`, and optional `--curiosities` chapter. |
| `doctor` | Check Python version, `markdown_it`, `pypdf`, 8 bundled font SHA-256 checksums, Chrome, Typst (`>= 0.14.2`), `rsvg-convert`, and optional `verapdf`/`vale`/`mmdc`. |
| `lint <paths...>` | Enforce `HF-L001`–`HF-L012` errors (tables, math balance, Mermaid, banned URLs, links/`file://`, PII, required sections, heading hierarchy, `no_italics`, ATVD, math bans, audit tokens) and `HF-L020`–`HF-L028` warnings. |
| `audit-theme [slugs...]` | Validate WCAG 2.2 luminance ratio, APCA-W3 `Lc`, callout colors, and Galliussi `>= 3.5x` spacing across built-in and custom presets/callouts. |
| `render <target>` | Render standalone Markdown or manifest projects/booklets via `chrome` or `typst` (`--preset`, `--engine`, `--pdf-standard`, `--density`, `--medium`, `--large-print`, `--ink-mode`, `--booklet`, `-o`). |
| `audit-pdf <pdfs...>` | Inspect PDF validity, `/Info` + XMP titles, `/Lang`, `/StructTreeRoot`, `/MarkInfo`, `/Outlines`, Type 3 vs embedded fonts, link URIs, text leaks, PII, multi-colorspace extraction, orphans, and optional `--require-ua1` / `verapdf`. |
| `probe-urls <file>` | SSRF-safe HTTP/HTTPS verifier (global-IP DNS pinning, `max_redirects = 3`, `512 KiB` cap, transparent UA, zero bot-gate bypass) tagging `HARD_EVIDENCE`, `UNVERIFIED_BLOCKED`, or `DEAD_LINK`. |
| `illustrate <subcmd>` | `svg2png` (symlink-rejected, `svgsafe`-sanitized stdin to `rsvg-convert`) and `verify` (stdlib PNG/JPEG header dimensions and `--dual-pair` stem checks) supporting SVG/matplotlib, live UI screenshots, and opt-in concept art. |
| `publish` | Atomic `--target local|drive|git` archive tuck or portable export with zero-symlink guard, optional Google Drive sync target (`--target drive` preserves Drive stubs; verifier configurable via `HYPERFOCUSED_DRIVE_VERIFIER`, default `gdrive`), PII/link containment checks, `--dry-run`, `--verify-only`, and rollback journal. |

Exit codes: `0` OK, `1` FAIL, `2` USAGE, `3` MISSING_DEP, `4` EXTERNAL_FAIL.

## Preset Summary (8 Built-In Slugs)

All presets use bundled `Atkinson Hyperlegible Next` and `Atkinson Hyperlegible Mono`. See [skills/hyperfocused/references/editorial_profiles.md](skills/hyperfocused/references/editorial_profiles.md) for full rules and manual reviewer checklists.

| Preset | Default Engine | Primary Use Case & Signature Rules |
| --- | --- | --- |
| `technical-guide` | `chrome` | Dense engineering reference (`10.0pt`/`10.5pt` print); `ban_audit_tokens = true`. |
| `workbench-howto` | `chrome` | Bench manual with `22mm`/`13mm` duplex gutters and ANSI Z535.6 tethered safety callouts (`DANGER`, `WARNING`, `CAUTION`, iconless `NOTICE`). |
| `systems-monograph` | `chrome` (Typst ok) | Analytical chapter format (`450–800` words, `max_para_lines = 3`). |
| `dyslexia-zine` | `chrome` | Cognitive-ergonomics zine; Galliussi `>= 3.5x` spacing, `2–3` column tables, bold lead-in anchors. |
| `kids` | `chrome` | Youth curiosity edition with `"Try It Yourself!"` box and `HF-L-KIDS-HAZARD` screening. |
| `teens` | `chrome` | Teen curiosity edition (`450–750` words) requiring `"How Do We Know?"` methodology section. |
| `accessible-ear-first` | **`typst` (enforced)** | Screen-reader/low-vision booklet; `14pt` default (`12pt` compact / `18pt` large print), mandatory `ua-1`, `no_italics`, `no_spatial_color_only`, ATVD (`Overview -> Values -> Presentation`). |
| `executive-brief` | `chrome` | Decision brief (`<= 900` words, `max_kpis = 4`, `max_matrix_dim = 4`, advisory `<= 2` pages). |

## Chrome vs Typst PDF/UA-1 Tradeoffs

| Dimension | `chrome` (default) | `typst` (`>= 0.14.2`) |
| --- | --- | --- |
| Layout engine | CSS Paged Media (`@page :left/:right`, flexbox, tables) | Native Typst typesetting (`#figure`, `#block(sticky: true)`) |
| PDF/UA-1 compliance | Produces PDF 1.4 without XMP `pdfuaid:part=1` (outlines via `--generate-pdf-document-outline`) | Produces PDF 1.7 with XMP `pdfuaid:part=1`, `/MarkInfo`, `/StructTreeRoot`, `/Outlines` when `--pdf-standard ua-1` is passed |
| Unsupported standards | No PDF/UA-1/UA-2 guarantee | **`ua-2` is NOT supported** (Typst 0.15 supports `ua-1` only; passing `ua-2` fails with exit `2`) |
| Math & accessibility | Semantic zero-JS HTML math; no native PDF/UA-1 math alt binding | `#math.equation(alt: "...", $...$)` with spoken English alt text required for `ua-1` |
| Font fidelity | Static TTF `@font-face` + `font-synthesis: none` | `--font-path` + `--ignore-system-fonts` |
| Print ink control | `--medium print` removes tinted `full_bleed_bg` | `--medium print` removes tint + `--ink-mode cmyk-k100` emits `cmyk(0%, 0%, 0%, 100%)` |

## `hyperfocused.toml` Schema Summary

`schema_version = 1` TOML manifest located at project root (discovered by walking upward):

- `[project]`: `slug` (single component), `title`, `subtitle`, `author`, `lang` (default `"en"`), `baseline_date`.
- `[paths]`: `output_dir` (must not be `/`, `$HOME`, or `.git/`), `assets_dir`, `profiles_dir` (strictly relative inside project root).
- `[[documents]]` / `[diataxis]`: Slot entries (`path`, `slot_type`, `preset`, `engine`, `density`, `medium`, `large_print`, `title`).
- `[[curiosities]]`: Booklet editions (`id`, `title`, `preset`, `source_dir`, `chapters`, `booklet_filename`, `engine`, `density`, `medium`, `large_print`, `dual_figure`, `intro_note`, `render_chapters`).
- `[lint]`: `extra_pii_patterns` (validated regex list), `banned_urls`, `required_tokens`.
- `[render]`: `engine`, `page_size`, `density`, `medium`, `pdf_standard`.
- `[mermaid_map]`: Diagram ID -> relative sanitized SVG path inside project root.
- `[[callouts]]`: Custom callout definitions (`kind`, `label`, `fg`, `bg`, `border`, `icon`, `title_match`, `block_role`, `safety_triangle`, `sticky`, `border_width_pt`, `badge_fg`, `badge_bg`).
- `[urls]` / `[publish]`: Optional probe and publish configuration tables.

## Testing

```bash
./scripts/run-tests.sh
```

Runs `unittest` discovery over `tests/unit` and `tests/integration` using an isolated temporary scratch directory (`${TMPDIR:-/tmp}`), and executes `ruff check src tests` if `ruff` is installed.

## License

Dual-licensed (`MIT AND OFL-1.1`):

- **Code, templates, schemas, and docs**: [MIT License](LICENSE).
- **Bundled static TTF fonts** under `src/hyperfocused/assets/fonts/` (`Atkinson Hyperlegible Next` and `Atkinson Hyperlegible Mono`): **SIL Open Font License 1.1** — see `OFL-AtkinsonHyperlegibleNext.txt` and `OFL-AtkinsonHyperlegibleMono.txt` in that directory.
