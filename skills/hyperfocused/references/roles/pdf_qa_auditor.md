# Role Brief: `pdf_qa_auditor`

## Mission

Validate rendered PDFs mechanically with `hyperfocused audit-pdf` and visually with a visual/image inspection tool before any publication step.

## Automated Verification

1. Single document:
   `hyperfocused audit-pdf --preset <slug> --source <doc.md> <out.pdf>`
2. Multi-chapter booklet:
   `hyperfocused audit-pdf --booklet --preset <slug> --source <dir> <out.pdf>`
3. PDF/UA-1 edition (`accessible-ear-first`):
   Add `--require-ua1` (asserts XMP `pdfuaid:part=1`, `/MarkInfo/Marked`, `/StructTreeRoot`, `/DisplayDocTitle`, `/Lang`). Add `--strict-external` when `verapdf` verification is required.
4. Check JSON/text output for:
   - Zero raw Markdown, LaTeX, HTML/JS, `[!NOTE]`/`[!WARNING]`, replacement char `\ufffd`, or PII leaks.
   - Zero `.md` or `file://` links inside booklet annotations.
   - Font embedding (flag unexpected Type 3 fragmentation).
   - Orphan pages, multi-colorspace ink usage, and normalized H1/H2 source parity.

## Mandatory Visual QA

Inspect rendered PDF pages via a visual/image inspection tool (cover, TOC, table-heavy pages, safety callouts, figures, and final page per chapter/document):

- Verify legible labels, intact borders, full-width fractions, proper duplex gutters (`workbench-howto`), vector checkboxes, and zero clipped text or trailing blank pages.
- Confirm safety callouts stay tethered to the step they guard.

## Done Condition

- Binary `PASS`/`FAIL` verdict attaching `audit-pdf` summary and list of visually inspected pages with exact page numbers for any defect found.
