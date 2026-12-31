# Agent Instructions (`hyperfocused`)

Operational contract for agents working in `hyperfocused`.

## Hard Invariants

- **Branch**: Keep the repository on `main`.
- **Atomic Commits**: Every commit `MUST` be atomic and self-contained.
- **Dual-Surface Docs**: After changes to code, CLI, templates, schemas, or scripts, update both human docs (`README.md`, `QUICKSTART.md`) and agent docs (`AGENTS.md`, `GEMINI.md`, `skills/*/SKILL.md`).
- **Zero Secrets or Personal Identifiers**: `MUST NOT` commit tokens, credentials, personal paths, emails (beyond standard git metadata/license), UUIDs, or private workspace/document IDs.
- **Plugin Manifest**: Keep `plugin.json` restricted to valid top-level fields only.
- **No Root `agents/` or `rules/`**: `MUST NOT` create a plugin-root `agents/` directory or `rules/AGENTS.md`. Keep agent role briefs inside `skills/*/references/roles/`.

## Package Layout

```text
hyperfocused/
├── plugin.json                        # Antigravity plugin manifest
├── pyproject.toml                     # Hatchling build (MIT AND OFL-1.1)
├── bin/hyperfocused                   # Bash launcher wrapper
├── scripts/run-tests.sh               # Unit/integration runner + optional ruff
├── assets/logo.svg                    # Plugin logo
├── skills/
│   ├── hyperfocused/                  # Core SKILL.md, references/, references/roles/
│   ├── hyperfocused-curiosities/      # Multi-edition booklets SKILL.md + role
│   ├── hyperfocused-illustrate/       # 3-mode illustration SKILL.md + role
│   └── hyperfocused-publish/          # Gate chain & publish SKILL.md + role
├── src/hyperfocused/
│   ├── cli.py                         # Lazy subcommand dispatcher (9 commands)
│   ├── models.py                      # Frozen dataclasses & ExitCode/Severity enums
│   ├── manifest.py                    # TOML manifest loader & path confinement
│   ├── init_cmd.py                    # `init` subcommand
│   ├── doctor.py                      # `doctor` subcommand & font SHA manifest
│   ├── svgsafe.py                     # Strict SVG sanitizer (no XXE/script/ext href)
│   ├── assets/fonts/                  # Bundled SIL OFL 1.1 Atkinson static TTFs
│   ├── templates/                     # `hyperfocused.toml.tmpl`, `document.md.tmpl`
│   ├── presets/                       # `schema.py`, `alerts.toml`, `profiles/*.toml`
│   ├── parse/                         # `ir.py`, `latex.py`, `markdown.py`, `mermaid.py`
│   ├── render/                        # `backend.py`, `css.py`, `chrome.py`, `typst.py`, `cmd.py`
│   ├── qa/                            # `pii.py`, `wcag.py`, `theme_audit.py`, `lint.py`, `pdf_audit.py`, `url_probe.py`
│   ├── illustrate/                    # `cli_cmd.py` (`svg2png`, `verify`)
│   └── publish/                       # `local.py` (`local`/`drive`/`git`), `git_export.py`
└── tests/
    ├── _support.py                    # Test sys.path & optional-dep skip helpers
    ├── unit/
    └── integration/
```

## Frozen Module Contracts

- `cli.py`: Lazy `SUBCOMMANDS` map for `init`, `doctor`, `lint`, `audit-theme`, `render`, `audit-pdf`, `probe-urls`, `illustrate`, `publish`. Each module exports `add_parser(subparsers)` and `run(args) -> int`.
- `models.py`: Frozen `Finding`, `AuditReport`, `CalloutSpec`, `DocumentSlot`, `EditionSpec`, `ProjectManifest`, plus `ExitCode` (`0`=OK, `1`=FAIL, `2`=USAGE, `3`=MISSING_DEP, `4`=EXTERNAL_FAIL) and `Severity`.
- `manifest.py`: `schema_version = 1`; rejects absolute/traversal paths for project assets/chapters/mermaid maps; forbids `output_dir` pointing to `/`, `$HOME`, or `.git/`.
- `parse/ir.py`: 15 frozen `MathNode` variants plus inline/block/document/booklet IR nodes.
- `presets/schema.py`: Strict top-level and `[editorial]` allowlists, acyclic `extends` resolution, single-component slugs, `resolve_typography()` (rejects `large_print=True` when `density != "standard"`).
- `render/backend.py`: `RenderBackend` protocol, `VALID_ENGINES = {"chrome", "typst"}`, `VALID_PDF_STANDARDS = {"", "ua-1"}` (explicitly rejects `"ua-2"`), enforced-engine precedence guard.
- `qa/pii.py`: `scan_pii()` (`HF-PII-PATH`, `HF-PII-URI`, `HF-PII-EMAIL`, `HF-PII-UUID`, `HF-PII-DRIVE`, `HF-PII-TOKEN`, `HF-PII-EXTRA`).
- `svgsafe.py`: `sanitize_svg()` rejects `DOCTYPE`, `ENTITY`, XInclude, `<script>`, `<foreignObject>`, `<iframe/embed/object>`, `on*` attributes, and non-allowlisted `href` targets.

## Commands

- Run CLI: `./bin/hyperfocused --help` (or `./bin/hyperfocused <subcommand> --help`).
- Run tests & lint: `./scripts/run-tests.sh` (creates isolated temporary scratch dir under `${TMPDIR:-/tmp}`, runs unit + integration `unittest`, and runs `ruff check src tests` if installed).

## Skill Index

- `skills/hyperfocused/SKILL.md` — Core orchestration, corpus audit & re-organization (`research_spine.md`), 9 subcommands, 8 presets, references, and 5 roles.
- `skills/hyperfocused-curiosities/SKILL.md` — Multi-edition curiosity booklets.
- `skills/hyperfocused-illustrate/SKILL.md` — 3-mode illustration pipeline (SVG/matplotlib, live app/UI screenshots, opt-in generative concept art).
- `skills/hyperfocused-publish/SKILL.md` — Release gate chain and atomic publishing.
