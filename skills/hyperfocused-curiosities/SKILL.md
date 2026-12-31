---
name: hyperfocused-curiosities
description: Builds multi-edition curiosity booklets from shared verified research specs across dyslexia-zine, kids, teens, accessible-ear-first, executive-brief, and systems-monograph presets.
---

# Hyperfocused Curiosities

Compiles audience-tailored companion booklets from one verified research spine while keeping facts invariant and voice, structure, and accessibility tailored to each reader.

## Supported Editions

See [../hyperfocused/references/editorial_profiles.md](../hyperfocused/references/editorial_profiles.md) for complete rules and human-review checklists:

- `systems-monograph` — Analytical deep-dive chapters (`450–800` words, `max_para_lines=3`).
- `dyslexia-zine` — Cognitive-ergonomics zine; left-aligned (ragged-right), Galliussi `>= 3.5x` spacing, `2–3` column tables (`max_table_cols_warn`), bold lead-in anchors.
- `kids` — Hands-on youth edition with `"Try It Yourself!"` `ActivityBox`; screened by `HF-L-KIDS-HAZARD` for physical safety hazards.
- `teens` — Methodological edition (`450–750` words) requiring `"How Do We Know?"` section; strictly non-condescending tone.
- `accessible-ear-first` — Screen-reader/low-vision booklet; enforces `typst` `--pdf-standard ua-1`, `14pt` default (`12pt` compact / `18pt` large print), no italics, no spatial/color-only references, and W3C WAI `Audio-Tactile Visual Description` (`Overview -> Values -> Presentation`).
- `executive-brief` — Compact synthesis (`<= 900` words, `max_kpis=4`, `max_matrix_dim=4`, advisory `<= 2` pages).

## Workflow

1. **Plan Editions**: Declare `[[curiosities]]` tables in `hyperfocused.toml` with unique single-component `id`, `preset`, `source_dir`, ordered `chapters`, and optional `booklet_filename` / `dual_figure`.
2. **Draft Chapters**: Follow [curiosity_editor.md](references/roles/curiosity_editor.md). Keep quantitative facts, citations, and evidence tags aligned with the disjoint numbered spec modules.
3. **Illustrate Carefully**: Apply the Seductive Details principle — never inject decorative AI art into analytical data spreads. Enable `dual_figure = true` only when pairing `<stem>_concept` with `<stem>_computed`. Delegate assets to `hyperfocused-illustrate`.
4. **Lint & Audit Theme**: Run `hyperfocused audit-theme` and `hyperfocused lint --preset <slug> <chapter.md>` before rendering. Fix all `HF-L001`–`HF-L012` errors and review `HF-L020`–`HF-L028` warnings.
5. **Render Booklet**: Run `hyperfocused render --booklet --manifest hyperfocused.toml` (or per-edition `--preset <slug> --engine typst --pdf-standard ua-1` for `accessible-ear-first`).
6. **Verify PDF**: Run `hyperfocused audit-pdf --booklet --source <dir> <out.pdf>` (add `--require-ua1` for `accessible-ear-first`) and visually inspect rendered pages via a visual/image inspection tool.

## Manual Review Scope

Automated lint covers structure, leaks, contrast, math bans, and hazard tokens. Reviewers `MUST` separately verify:

- Dale-Chall / readability appropriateness (do not rely on naive `FKGL`).
- Non-condescending youth voice (`kids` and `teens`).
- Zero-Adjective register where required and myth avoidance (`OpenDyslexic`, `Bionic Reading`, `Irlen` overlays).

See `hyperfocused render --help` and `hyperfocused lint --help` for full CLI flags.

## Role Brief

- [curiosity_editor.md](references/roles/curiosity_editor.md) — Audience adaptation without factual drift.
