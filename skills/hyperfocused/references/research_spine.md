# Research Spine & Falsifier Verification Protocol

Standard workflow for auditing existing suites and producing grounded, falsified research modules before drafting any guide or curiosity booklet.

## 0. Corpus Audit & Re-Organization (Existing Suites)

When reorganizing, refreshing, or consolidating an existing folder of guides, reports, or booklets, complete this phase before creating or editing specs and drafts:

1. **Read-Only Inventory**: Catalog existing folders, repositories, manifests, rendered artifacts, and live system state without modifying files. Record file paths, versions, baseline dates, audience targets, and source dependencies.
2. **Deduplication & Drift Reconciliation**: Flag superseded files, conflicting facts or thresholds, overlapping topic coverage, stale version pins, dead links, and missing presets or editions. Tag unresolved conflicts for falsifier verification under Section 3.
3. **Architecture Proposal (Human Sign-Off)**: Map the suite into a unified Diátaxis + Multi-Audience Curiosity information architecture in a reviewable user-facing spec artifact (for human review and sign-off) before drafting:
   - `00` Overview / Index (navigation map, audience matrix, baseline metadata).
   - `01..0N` Technical / Workbench core guides (disjoint Diátaxis slots).
   - `curiosities/00..0N` multi-audience editions (`systems-monograph`, `dyslexia-zine`, `kids`, `teens`, `accessible-ear-first`, `executive-brief`).
4. **Non-Destructive Rollout**: After human sign-off, publish regenerated output into a versioned sibling directory and archive superseded files only with explicit approval. `MUST NOT` silently overwrite existing published reports.

## 1. Disjoint Spec Spine (`00..0N`)

Partition the topic into non-overlapping numbered Markdown modules under a scratch or project `specs/` directory so parallel researchers never collide on scope or duplicate claims:

| Slot | Role | Typical Scope |
| --- | --- | --- |
| `00_scope_and_constraints.md` | Framing | Audience presets, acceptance criteria, safety boundaries, out-of-scope list, baseline date. |
| `01_<subsystem_or_pillar>.md` | Primary Evidence | Architecture, measurements, standards, primary citations, tables. |
| `02_<subsystem_or_pillar>.md` | Primary Evidence | Distinct domain slice (zero overlap with `01_`). |
| `0N_<synthesis_or_bom>.md` | Cross-Cut | Tradeoff matrix, bill of materials, or migration checklist referencing `01..0(N-1)`. |

Every module `MUST` record explicit sources, exact measurements/thresholds, and an evidence tag per substantive claim. Authors `MUST` use relative references inside the project and `MUST NOT` embed personal paths, tokens, UUIDs, or private workspace/document IDs.

## 2. Optional External Research Ingest

For broad multi-site sweeps, BOM sourcing, or literature comparisons that would burn high token volume:

1. **Seed Prompt**: Request a structured table containing exact numeric claims, primary URLs (specs, RFCs, datasheets, peer-reviewed papers), publication dates, and explicit contradictions/gaps.
2. **Export / Capture**: Save the resulting text or Markdown table into a temporary scratch file under `${TMPDIR:-/tmp}` (or read a user-specified exported doc). Keep raw web exports out of version control until verified.
3. **CLI Ingest & Link Audit**: Run `hyperfocused probe-urls <draft_or_export.md> --json-out "${TMPDIR:-/tmp}/url_report.json"` to verify every URL through the SSRF-safe probe (DNS global-IP pinning, `max_redirects = 3`, `512 KiB` body cap, zero bot-gate bypass).
4. **Promote Verified Claims**: Copy only checked rows into the owning spec module with updated evidence tags. Treat any unprobed external research assertion as `SEARCH_SNIPPET` or `UNVERIFIED` until independently confirmed against primary output.

## 3. Independent Falsifier Verification

Every spec module undergoes independent adversarial review before drafting begins:

- **Independence**: Assign a falsifier reviewer who did not author the spec module. Keep the spec module read-only during review and record findings in a separate review report.
- **Bounded Revision**: Run an initial full adversarial audit, author remediation, and targeted re-verification of fixed findings. Downgrade unresolved conflicts to `CONFLICTED/UNVERIFIED` or escalate to the human owner rather than looping indefinitely.
- **Falsifier Mandate**: Actively attempt to break calculations, unit conversions, boundary conditions, safety ratings, standards citations, and version claims. Emit binary `PASS` / `FAIL` verdicts with exact reproduction evidence.

## 4. 10-Tag Evidence Taxonomy

Use exact uppercase tags inside research specs and review logs. For final reader-facing editions where `ban_audit_tokens = true` (`technical-guide`), resolve or translate internal tags before publishing (`HF-L012`).

| Tag | Meaning | Publication Gate |
| --- | --- | --- |
| `HARD_EVIDENCE` | Verified directly by live command output, primary datasheet/standard, peer-reviewed full text, or `200 OK` probed primary URL. | Approved for definitive claims. |
| `SEARCH_SNIPPET` | Seen only in a search snippet or secondary summary without reading the primary source. | Qualify explicitly or verify before release. |
| `MODEL_ASSUMPTION` | Derived by engineering estimate, prior knowledge, or unverified formula input. | Label as assumption; never present as measured fact. |
| `UNVERIFIED_BLOCKED` | External resource blocked by `401`/`403`/`429`/`503`, CAPTCHAs or anti-bot verification gates. | Do not bypass; keep tagged and seek alternate primary source. |
| `DEAD_LINK` | External URL returned `404` or `410` (or confirmed defunct). | Remove or replace with archived/canonical source before release. |
| `UNVERIFIED` | Claim recorded during scoping or ingestion with no verification pass yet. | Blocking for `HARD_EVIDENCE` claims; resolve during review. |
| `UNVERIFIED_PHYSICAL_CHECK` | Requires physical bench measurement, caliper/multimeter reading, or hardware observation not performed in software. | Flag clearly as bench-pending step for the human operator. |
| `UNVERIFIED_TRANSITION_DETAIL` | Edge case or handoff behavior (e.g., power-up transient, version migration corner) not empirically tested. | Document as caveat; test before claiming guaranteed behavior. |
| `CONFLICTED/UNVERIFIED` | Two or more primary or credible sources disagree and reconciliation failed after targeted re-verification. | Present the conflict transparently; never silently pick one side. |
| `FALSIFIED` | Claim disproved by live reproduction, counterexample, calculation, or authoritative erratum. | `MUST` be removed or corrected before release. |

## 5. Promoting Specs to Drafts

- Only `HARD_EVIDENCE` claims may stand as unqualified assertions.
- Preserve units, baselines, and version pins (`typst >= 0.14.2`, `PDF/UA-1`, etc.) verbatim from the numbered spec modules.
- Run `hyperfocused probe-urls` on final drafts after rewriting links to catch typos or newly dead URLs.
