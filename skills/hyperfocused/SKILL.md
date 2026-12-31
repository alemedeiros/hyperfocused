---
name: hyperfocused
description: Orchestrates evidence-verified technical guides, workbench how-tos, and multi-audience booklets using the hyperfocused CLI, 8 editorial presets, and independent falsifier review loops.
---

# Hyperfocused Core Workflow

End-to-end orchestration for researching, verifying, drafting, rendering, auditing, and publishing portable Markdown and PDF editions.

## Pipeline Overview

1. **Scaffold & Check**: Run `hyperfocused init` (or locate `hyperfocused.toml`) and `hyperfocused doctor` to verify runtime tools and bundled SIL OFL 1.1 `Atkinson Hyperlegible Next` / `Mono` fonts.
2. **Research Spine**: For existing suites, run a read-only corpus audit and re-organization proposal (for human review and sign-off) first; then partition domain topics into disjoint numbered spec modules with the 10-tag evidence taxonomy and independent falsifier review. See [research_spine.md](references/research_spine.md).
3. **Draft & Verify**: Author Markdown targeting one or more presets. Run `hyperfocused probe-urls` for cited external links, `hyperfocused audit-theme` for contrast and spacing rules, and `hyperfocused lint` for IR, PII, link, math, and editorial checks.
4. **Illustrate**: Delegate deterministic SVG/matplotlib figures, live app/UI screenshot captures, and opt-in generative concept art to `hyperfocused-illustrate` (`hyperfocused illustrate svg2png` / `verify`).
5. **Render & Audit**: Run `hyperfocused render` (`chrome` default; `typst` `--pdf-standard ua-1` mandatory for `accessible-ear-first`), then `hyperfocused audit-pdf` plus visual page inspection via a visual/image inspection tool.
6. **Publish**: Delegate target export and archive tucking to `hyperfocused-publish` (`hyperfocused publish`).

## CLI Subcommands

All 9 subcommands support `--help` (run `hyperfocused <cmd> --help` for flags):

- `init` — Scaffold `hyperfocused.toml` and starter document (`--curiosities` optional).
- `doctor` — Check Python deps, 8 bundled font SHA-256 checksums, Chrome, Typst, `rsvg-convert`, and optional `verapdf`/`vale`/`mmdc`.
- `lint` — Validate IR rules (`HF-L001`–`HF-L028`), PII, math, links, Mermaid, and preset editorial constraints.
- `audit-theme` — Verify WCAG 2.2, APCA `Lc`, callout colors, and Galliussi `>= 3.5x` spacing.
- `render` — Compile standalone Markdown or manifest projects to PDF via `chrome` or `typst`.
- `audit-pdf` — Check PDF structure, leaks, PII, fonts, orphans, XMP/UA-1 tags, and outlines.
- `probe-urls` — SSRF-safe external link verifier tagging `HARD_EVIDENCE`, `UNVERIFIED_BLOCKED`, or `DEAD_LINK`.
- `illustrate` — `svg2png` (`rsvg-convert` sanitized stdin) and `verify` (header dimensions and `--dual-pair`).
- `publish` — Atomic `--target local|drive|git` archive tuck or portable export with rollback journal.

## Audience & Editorial Presets

See [editorial_profiles.md](references/editorial_profiles.md) for typography, contrast, callout, and manual-review checklists:

- `technical-guide` — Dense engineering reference; Chrome default; bans internal audit tokens.
- `workbench-howto` — Bench manual; asymmetric duplex gutters; ANSI Z535.6 tethered safety callouts.
- `systems-monograph` — Long-form analytical monograph; tight paragraph line budget (`max_para_lines=3`).
- `dyslexia-zine` — Cognitive-ergonomics edition; wide spacing, `2–3` column tables, bold lead-in anchors.
- `kids` — Youth curiosity edition; clear hazard screening (`HF-L-KIDS-HAZARD`) and `"Try It Yourself!"` box.
- `teens` — Teen curiosity edition; methodology-first `"How Do We Know?"` section, non-condescending voice.
- `accessible-ear-first` — Screen-reader and low-vision edition; enforces `typst` `--pdf-standard ua-1`, no italics, ATVD required.
- `executive-brief` — Compact decision brief; advisory KPI/matrix (`max_kpis=4`, `max_matrix_dim=4`) and page limits.

## Sibling Skills

- `hyperfocused-curiosities` — Multi-edition curiosity booklets (`dyslexia-zine`, `kids`, `teens`, `accessible-ear-first`, `executive-brief`).
- `hyperfocused-illustrate` — 3-mode pipeline: deterministic SVG/matplotlib, live UI/app screenshots, and opt-in generative concept art.
- `hyperfocused-publish` — Gate chain from `lint` and `audit-theme` through `render`, `audit-pdf`, and `publish`.

## Role Briefs

- [researcher.md](references/roles/researcher.md) — Disjoint spec authoring and evidence tagging.
- [falsifier_reviewer.md](references/roles/falsifier_reviewer.md) — Independent adversarial claim verification.
- [technical_author.md](references/roles/technical_author.md) — Diátaxis-aligned technical and workbench drafting.
- [accessibility_editor.md](references/roles/accessibility_editor.md) — WCAG/APCA, ATVD, myths, and voice QA.
- [pdf_qa_auditor.md](references/roles/pdf_qa_auditor.md) — `audit-pdf` plus visual page review via visual inspection.

## Hard Safety Rules

- `MUST NOT` embed tokens, credentials, personal paths, emails, UUIDs, or private workspace/document IDs.
- `MUST NOT` bypass bot gates, CAPTCHAs, or `401`/`403`/`429`/`503` responses; tag them `UNVERIFIED_BLOCKED`.
- `MUST` pass `--pdf-standard ua-1` (never unsupported `ua-2`) when invoking Typst.
