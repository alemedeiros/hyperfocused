# Gemini Instructions (`hyperfocused`)

Follow [AGENTS.md](AGENTS.md) for all repository invariants and packaging contracts.

## Modular Skills

- [skills/hyperfocused/SKILL.md](skills/hyperfocused/SKILL.md) — Core workflow, corpus re-organization (`research_spine.md`), 9 CLI subcommands, 8 presets, and editorial profiles.
- [skills/hyperfocused-curiosities/SKILL.md](skills/hyperfocused-curiosities/SKILL.md) — Multi-edition curiosity booklets (`systems-monograph`, `dyslexia-zine`, `kids`, `teens`, `accessible-ear-first`, `executive-brief`).
- [skills/hyperfocused-illustrate/SKILL.md](skills/hyperfocused-illustrate/SKILL.md) — 3-mode pipeline: SVG/matplotlib (`svg2png`), live app/UI screenshots, and opt-in generative concept art + `verify`.
- [skills/hyperfocused-publish/SKILL.md](skills/hyperfocused-publish/SKILL.md) — Release gate chain (`lint` -> `audit-theme` -> `render` -> `audit-pdf` -> `publish`).

## Verification

- CLI wrapper: `./bin/hyperfocused --help`
- Test suite: `./scripts/run-tests.sh`
