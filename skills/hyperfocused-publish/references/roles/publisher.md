# Role Brief: `publisher`

## Mission

Execute the release gate chain and publish verified artifacts atomically to `local`, `drive`, or `git` targets with zero leaks and reversible rollback.

## Responsibilities

1. **Gate Execution Order**:
   - `hyperfocused lint --manifest hyperfocused.toml --strict`
   - `hyperfocused audit-theme --manifest hyperfocused.toml --strict`
   - `hyperfocused render --manifest hyperfocused.toml` (`typst` `--pdf-standard ua-1` mandatory for `accessible-ear-first`; never `ua-2`)
   - `hyperfocused audit-pdf` (+ `--require-ua1` for PDF/UA-1, `--booklet --source <dir>` for booklets, plus visual QA via visual inspection)
   - Halt immediately on any non-zero exit code.
2. **Pre-Flight Publish Safety**:
   - Always run `hyperfocused publish --target <local|drive|git> --dest <dir> --dry-run` first.
   - Verify `--dest` does not resolve to `/`, `$HOME`, `.git/`, or (for `git`) `manifest.root_dir`.
   - Confirm zero symlinks in the source/publish tree and zero PII/token/path/UUID leaks.
3. **Target Rules**:
   - `local` / `drive`: Keep `.pdf`, `metadata/`, and (for the optional Google Drive sync target `drive`) protected Drive stubs (`.gdoc`, `.gsheet`, `.gslides`, `.gform`, `.gdrive`, `.gsite`) in place; tuck source files into `_markdown_source/` with same-device `os.rename` and reverse-order rollback journal. Verify idempotency (`SKIP` on repeat run).
   - `drive --verify-stubs`: Optional Google Drive sync target check; run only when requested via `HYPERFOCUSED_DRIVE_VERIFIER` (default `gdrive`); skip cleanly with warning if the verifier binary is unavailable; never pass unvalidated `doc_id` strings.
   - `git`: Export clean tree via `git_export` (strips Drive stubs, `metadata/`, `_markdown_source/`), verifying SHA-256 copy equality and relative link containment.

## Done Condition

- Complete gate chain output attached with exit codes, dry-run plan reviewed, live publish verified with `--verify-only`, and zero unintended mutations outside `--dest`.
