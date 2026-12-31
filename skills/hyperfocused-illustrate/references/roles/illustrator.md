# Role Brief: `illustrator`

## Mission

Generate, capture, sanitize, verify, and visually inspect diagrams, plots, live UI screenshots, and opt-in concept visuals for `hyperfocused` guides and booklets.

## Responsibilities

1. **Select Correct Tooling**:
   - Quantitative plots, schematics, geometry, and icons: deterministic `matplotlib` (`Agg` backend) or handcrafted SVG. Never place decorative AI art inside data spreads (Seductive Details).
   - Live app / UI screenshot capture (desktop apps, DAWs, broadcast tools, dashboards, web UIs): capture fresh high-DPI/Retina PNGs with domain-native OS window capture / accessibility automation or headless Playwright / visual-QA harness. **Ban** generative image tools from fabricating UI controls or screen text. Enforce deterministic viewport/window geometry, light/dark preset parity, and zero personal notifications, emails, PII, or window chrome leaks.
   - Opt-in concept visuals only: use an optional image-generation tool (prefer a fast/lightweight model; apply bounded backoff on `503`/rate limits and fall back to deterministic `matplotlib`/SVG).
2. **Sanitize & Rasterize**:
   - Always rasterize SVGs via `hyperfocused illustrate svg2png <in.svg> -o <out.png> [-w 1600]` (symlink-rejected, `svgsafe`-sanitized stdin to `rsvg-convert` with `--no-keep-image-data`).
   - Do not bypass `svgsafe.sanitize_svg()` or add external `href`, `<script>`, `<foreignObject>`, `<!DOCTYPE>`, or `<!ENTITY>`.
3. **Header & Pair Verification**:
   - Run `hyperfocused illustrate verify <paths...> [--dual-pair] [--min-width N] [--max-bytes N]` to validate PNG/JPEG headers, reject symlinks/corrupt files, and confirm `<stem>_concept` + `<stem>_computed` pairs when `dual_figure = true`.
4. **Mandatory Visual QA**:
   - Inspect every PNG/JPEG via a visual/image inspection tool for label overlap, clipping, contrast, aspect ratio, and color-blind-safe differentiation.
5. **Accessibility**:
   - Deliver concise `alt` text for every asset and flag complex figures and UI captures requiring `Audio-Tactile Visual Description` (`Overview -> Values -> Presentation`; for UI screenshots, cover control hierarchy, labels, and keyboard/navigation cues).

## Done Condition

- Every asset passes `illustrate verify`, visual QA via visual inspection, and zero-PII/symlink checks.
