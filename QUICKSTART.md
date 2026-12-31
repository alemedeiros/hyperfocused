# `hyperfocused` Quickstart

Two copy-paste workflows using `./bin/hyperfocused` (or `hyperfocused` if installed on `PATH`).

## Flow 1: Standalone Single-File Render

Render a single Markdown file directly without creating a project manifest:

```bash
# Render notes.md with the dyslexia-zine preset via Chrome
hyperfocused render notes.md --preset dyslexia-zine -o out.pdf

# Optional: verify the generated PDF for leaks, PII, fonts, and orphans
hyperfocused audit-pdf --preset dyslexia-zine out.pdf
```

For an accessible screen-reader PDF/UA-1 edition (Typst is enforced automatically; `ua-2` is rejected):

```bash
hyperfocused render notes.md --preset accessible-ear-first --pdf-standard ua-1 -o out-ua1.pdf
hyperfocused audit-pdf --preset accessible-ear-first --require-ua1 out-ua1.pdf
```

## Flow 2: Full Manifest Project Lifecycle

Scaffold a project, verify tooling and themes, lint, render, audit, and publish atomically to a local directory:

```bash
# 1. Initialize project manifest and starter docs
hyperfocused init my-guide --slug my-guide --title "My Technical Guide"
cd my-guide

# 2. Check Python deps, 8 bundled font SHA-256 checksums, Chrome, Typst, and optional tools
hyperfocused doctor

# 3. Audit WCAG 2.2, APCA Lc, callout contrast, and Galliussi >= 3.5x spacing
hyperfocused audit-theme --manifest hyperfocused.toml

# 4. Lint Markdown sources for IR rules, PII, links, math, and editorial constraints
hyperfocused lint --manifest hyperfocused.toml docs/guide.md

# 5. Render PDF output(s) declared in the manifest (edit preset in hyperfocused.toml to one of the 8 built-ins)
hyperfocused render --manifest hyperfocused.toml

# 6. Audit rendered PDFs (plus inspect pages visually in your PDF viewer)
hyperfocused audit-pdf --source docs/guide.md output/*.pdf

# 7. Preview and execute an atomic local publish (tucks source files into _markdown_source/)
hyperfocused publish --manifest hyperfocused.toml --target local --dest ./dist --dry-run
hyperfocused publish --manifest hyperfocused.toml --target local --dest ./dist
```

Note: Replace `./dist` with a target directory strictly outside `.git/`, `/`, and `$HOME`. `local` and `drive` publish modes tuck source Markdown files into `_markdown_source/` while keeping rendered `.pdf` files and `metadata/` at the top level. `--target drive` is an optional Google Drive sync target that preserves Google Drive stub files (`.gdoc`, `.gsheet`, `.gslides`, `.gform`, `.gdrive`, `.gsite`) in place; optional read-only stub verification uses `HYPERFOCUSED_DRIVE_VERIFIER` (defaulting to `gdrive`). For portable repository export without Drive stubs or `_markdown_source/`, pass `--target git --dest ../exported-guide`.

## Next Steps

- Preset matrix & reviewer checklists: [skills/hyperfocused/references/editorial_profiles.md](skills/hyperfocused/references/editorial_profiles.md)
- Corpus audit, re-organization, research spine & falsifier loop: [skills/hyperfocused/references/research_spine.md](skills/hyperfocused/references/research_spine.md)
- 3-mode illustration pipeline (SVG/matplotlib, live UI screenshots, opt-in concept art): [skills/hyperfocused-illustrate/SKILL.md](skills/hyperfocused-illustrate/SKILL.md)
- Full CLI reference & schema: [README.md](README.md)
