---
name: hyperfocused-publish
description: Runs the end-to-end release gate chain (lint, audit-theme, render, audit-pdf, visual QA) and executes atomic local, drive, or git publishing with rollback safety.
---

# Hyperfocused Publish

Release gatekeeper enforcing zero-leak validation, theme compliance, dual-engine rendering, PDF/UA-1 auditing, visual QA, and atomic publishing across `local`, `drive`, and `git` targets.

## Mandatory Gate Chain

Execute in order; halt on any non-zero exit code:

1. **Lint Sources**:
   `hyperfocused lint --manifest hyperfocused.toml` (add `--strict` for release gates). Enforces `HF-L001`–`HF-L012` errors (tables, math balance, Mermaid, banned URLs, broken links/`file://`, PII, required sections, heading order, `no_italics`, ATVD, math bans, audit tokens) and reports `HF-L020`–`HF-L028` warnings.
2. **Audit Theme**:
   `hyperfocused audit-theme --manifest hyperfocused.toml --strict`. Confirms WCAG 2.2, APCA `Lc`, callout colors, and Galliussi `>= 3.5x` spacing for every active preset and custom callout.
3. **Render PDFs**:
   `hyperfocused render --manifest hyperfocused.toml` (or targeted `hyperfocused render <file> --preset <slug> -o <out.pdf>`).
   - Default engine is `chrome` (CSS Paged Media, sandboxed, isolated temp profile).
   - `typst` with `--pdf-standard ua-1` is **mandatory** for `accessible-ear-first` (enforced; `ua-2` is unsupported and rejected).
   - Use `--medium print` for toner-safe white backgrounds and `--ink-mode cmyk-k100` where required for Typst print output.
4. **Audit PDFs + Visual QA**:
   `hyperfocused audit-pdf --preset <slug> <out.pdf>` (add `--booklet --source <dir>` for multi-chapter booklets and `--require-ua1` for PDF/UA-1 editions; `--strict-external` requires `verapdf`).
   Inspect rendered pages visually with a visual/image inspection tool to catch layout, clipping, orphan, or diagram defects.
5. **Publish**:
   `hyperfocused publish --target local|drive|git --dest <dir> [--dry-run] [--verify-only]`.
   - Always preview with `--dry-run` before mutating a live destination.
   - `local` / `drive`: Two-phase pre-flight + reverse-order `os.rename` rollback journal; rejects symlinks, mixed partial state, cross-device moves, and PII leaks. Keeps `.pdf`, `metadata/`, and (for the optional Google Drive sync target `drive`) protected Drive stubs (`.gdoc`, `.gsheet`, `.gslides`, `.gform`, `.gdrive`, `.gsite`) in place while tucking source files into `_markdown_source/`.
   - `drive --verify-stubs`: Optional read-only Drive stub ID validation via `HYPERFOCUSED_DRIVE_VERIFIER` (defaulting to `gdrive`; strict regex; skipped with warning when the verifier binary is absent).
   - `git`: Exports clean portable tree (stripping Drive stubs, `metadata/`, `_markdown_source/`) with SHA-256 copy verification and PII/link scans.

## Safety Guards

- Refuse destinations resolving to `/`, `$HOME`, `.git/`, or (for `git`) `manifest.root_dir`.
- Zero symlinks allowed anywhere in publish source trees.
- Never publish raw PII, personal paths, UUIDs, tokens, or `file://` links (`HF-L005` rejects all `file://` hrefs unconditionally).

See `hyperfocused publish --help`, `hyperfocused render --help`, and `hyperfocused audit-pdf --help` for full flags.

## Role Brief

- [publisher.md](references/roles/publisher.md) — Pre-flight, rollback, stub protection, and release checklist.
