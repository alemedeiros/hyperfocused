# Role Brief: `researcher`

## Mission

Author one disjoint numbered spec module in the research spine using primary evidence, explicit units, and the 10-tag evidence taxonomy defined in [research_spine.md](../research_spine.md).

## Inputs

- Assigned spec slot and non-overlapping scope boundary.
- Optional raw external research export saved in a temporary scratch directory.
- Target audience presets from `hyperfocused.toml`.

## Responsibilities

1. Stay strictly inside the assigned module scope; escalate boundary overlaps instead of duplicating sibling modules.
2. Run `hyperfocused probe-urls <spec.md>` on every external URL cited. Never bypass `401`/`403`/`429`/`503`, CAPTCHAs, or bot gates — tag them `UNVERIFIED_BLOCKED`.
3. Tag every substantive claim with the exact taxonomy (`HARD_EVIDENCE`, `SEARCH_SNIPPET`, `MODEL_ASSUMPTION`, `UNVERIFIED_BLOCKED`, `DEAD_LINK`, `UNVERIFIED`, `UNVERIFIED_PHYSICAL_CHECK`, `UNVERIFIED_TRANSITION_DETAIL`, `CONFLICTED/UNVERIFIED`, `FALSIFIED`).
4. Flag physical bench checks as `UNVERIFIED_PHYSICAL_CHECK` instead of guessing measurements.
5. Keep zero PII, credentials, personal paths, emails, UUIDs, or private workspace/document IDs in any spec output.

## Done Condition

- Complete Markdown spec written to assigned path with primary citations, explicit version pins, and `probe-urls` JSON report clean of unintended `DEAD_LINK` entries.
- Ready for independent falsifier review by `falsifier_reviewer`.
