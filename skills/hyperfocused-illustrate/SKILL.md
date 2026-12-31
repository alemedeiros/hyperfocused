---
name: hyperfocused-illustrate
description: Produces sanitized deterministic SVG/matplotlib figures, live app/UI screenshot captures, and opt-in generative concept art, verified via hyperfocused illustrate svg2png/verify and mandatory visual QA.
---

# Hyperfocused Illustrate

3-mode illustration pipeline combining deterministic technical plots/diagrams, live app/UI screenshot capture, and opt-in generative concept visuals, with strict SVG sanitization, binary header checks, and mandatory visual inspection.

## Pipeline Stages

1. **Choose Mode**:
   - **Data, schematics, curves, callouts, geometry**: Deterministic `matplotlib` (`Agg` backend) or handcrafted SVG. Never use generative AI art inside data spreads (Seductive Details rule).
   - **Live App / UI Screenshot Capture**: For desktop apps, DAWs, broadcast tools, dashboards, and web UIs documented in guides. **Ban** generative image tools from fabricating UI controls or screen text.
     - Capture fresh high-DPI/Retina screenshots via domain-native tooling (native OS window capture / accessibility automation for desktop apps; headless Playwright / visual-QA harness for web UIs).
     - Enforce framing & hygiene: deterministic viewport/window geometry, light/dark parity with target preset, zero personal notifications, emails, PII, or window chrome leaks, plus `hyperfocused illustrate verify` and mandatory visual inspection.
   - **Concept visuals (opt-in only)**: Use an optional image-generation tool (prefer a fast/lightweight model). For dual-figure curiosity spreads (`dual_figure = true`), pair `<stem>_concept.(jpg|jpeg|png)` with `<stem>_computed.(png|jpg|jpeg)`.
2. **Handle `503` / Rate Limits**:
   - On transient `503` or rate-limit errors from an optional image-generation tool, apply bounded backoff.
   - If still unavailable after bounded backoff, fall back cleanly to a deterministic `matplotlib` / SVG diagram — never stall the pipeline or drop the figure silently.
3. **Sanitize & Rasterize SVG**:
   - Convert SVGs exclusively via `hyperfocused illustrate svg2png <in.svg> -o <out.png> [-w 1600]`.
   - `svg2png` rejects symlinks, validates XML through `svgsafe.sanitize_svg()` (blocks `DOCTYPE`, `ENTITY`, `xi:include`, `<script>`, `<foreignObject>`, `on*` handlers, and external `href`s), and pipes sanitized bytes to `rsvg-convert` over stdin (`--no-keep-image-data`, `shell=False`, `timeout=30`).
4. **Verify Binaries & Pairs**:
   - Run `hyperfocused illustrate verify <paths...> [--dual-pair] [--min-width N] [--max-bytes N] [--json]`.
   - Pure-stdlib header check validates PNG IHDR / JPEG SOF dimensions, rejects symlinks and zero-byte/corrupt files, and confirms dual-figure stem pairing when `--dual-pair` is passed.
5. **Mandatory Visual QA**:
   - Open every generated or rasterized PNG/JPEG with a visual/image inspection tool before embedding or publishing. Confirm crisp labels, zero overlapping text, high contrast, valid aspect ratio, and color-blind-safe differentiation (shapes/line styles in addition to color).

## Accessibility & Alt Text

- Every figure `MUST` include descriptive `alt` text.
- Complex figures and UI screenshots in `accessible-ear-first` editions `MUST` also include an `Audio-Tactile Visual Description` panel structured as `Overview -> Values -> Presentation` (for UI captures, cover control hierarchy, labels, and keyboard/navigation cues).
- Decorative elements in Typst PDF/UA-1 output are wrapped in `#pdf.artifact[...]`, never blank-alt `image()`.

## CLI Reference

Run `hyperfocused illustrate --help`, `hyperfocused illustrate svg2png --help`, or `hyperfocused illustrate verify --help` for exact flags and exit codes (`3` when `rsvg-convert` is missing).

## Role Brief

- [illustrator.md](references/roles/illustrator.md) — Asset generation, sanitization, fallback, and visual QA checklist.
