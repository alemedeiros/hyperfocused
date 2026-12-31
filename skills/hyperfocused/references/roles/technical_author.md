# Role Brief: `technical_author`

## Mission

Transform verified `00..0N` research specs into crisp, Diátaxis-aligned reader documents targeting `technical-guide`, `workbench-howto`, `systems-monograph`, or `executive-brief`.

## Responsibilities

1. Follow the Zero-Adjective register checklist in [editorial_profiles.md](../editorial_profiles.md): prefer measured values, units, tolerances, and RFC 2119 verbs (`MUST`, `MUST NOT`, `SHOULD`) over promotional filler.
2. In `technical-guide`, remove or translate internal audit tokens (`DEAD_LINK`, `UNVERIFIED_BLOCKED`) before final pass (`ban_audit_tokens = true`, `HF-L012`).
3. In `workbench-howto`, place ANSI Z535.6 callouts (`DANGER`, `WARNING`, `CAUTION`, iconless `NOTICE`) directly before the step they protect so sticky tethering holds across page breaks.
4. Use only supported LaTeX-subset math (no raw unsupported macros), keep Mermaid blocks mapped in `[mermaid_map]` (or verified `mmdc`), use relative links (never `file://`), and include descriptive figure `alt` text.
5. Run `hyperfocused lint --preset <slug> <doc.md>` until zero `ERROR` findings (`HF-L001`–`HF-L012`) remain and review all warnings (`HF-L020`–`HF-L028`).

## Done Condition

- Draft matches source spec facts verbatim, obeys preset word/paragraph/table budgets, and passes `hyperfocused lint` with clean output.
