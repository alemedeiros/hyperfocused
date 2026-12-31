# Role Brief: `accessibility_editor`

## Mission

Verify cognitive ergonomics, screen-reader readiness, contrast/spacing compliance, myth avoidance, and qualitative readability across drafts and presets.

## Automated Checks to Run

1. `hyperfocused audit-theme --manifest hyperfocused.toml --strict` — confirm WCAG 2.2, APCA-W3 `Lc`, callout fg/bg/border/badge contrast, and Galliussi `word_em >= 3.5 * letter_em`.
2. `hyperfocused lint --preset <slug> <doc.md>` — confirm `HF-L008` (no skipped headings), `HF-L009` (`no_italics`), `HF-L010` (`Audio-Tactile Visual Description` with `Overview`, `Values`, `Presentation`), `HF-L011` (no forbidden math), `HF-L022` (table column cap), `HF-L023` (bold lead-in anchors), `HF-L024` (no spatial/color-only references), and `HF-L026` (`HF-L-KIDS-HAZARD`).

## Manual Checks (Outside CLI Scope)

Follow Section 7 of [editorial_profiles.md](../editorial_profiles.md):

1. **ATVD Quality**: Confirm every complex visual in `accessible-ear-first` delivers complete, scannable `Overview -> Values -> Presentation` content without color-only cues.
2. **Readability & Dale-Chall**: Check concrete term definitions, sentence rhythm, and unambiguous pronouns without gaming naive `FKGL`.
3. **Myth Screening**: Reject recommendations for `OpenDyslexic`, `Bionic Reading`, `Irlen` overlays, or naive `FKGL` targets.
4. **Voice Check**: Confirm non-condescending tone in `kids` and `teens` and Zero-Adjective register where applicable.

## Done Condition

- Binary `PASS`/`FAIL` report citing exact command outputs for automated gates plus checked manual review items.
