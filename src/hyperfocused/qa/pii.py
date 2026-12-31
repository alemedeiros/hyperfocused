"""PII, secret, and local-path scanner."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class PiiMatch:
    rule_id: str
    kind: str
    match_text: str
    line: int
    col: int
    start: int
    end: int


_NIL_UUID = "00000000-0000-0000-0000-000000000000"

_EXEMPT_EMAIL_DOMAIN_RE = re.compile(
    r"@(?:example\.(?:com|org|net)|localhost|invalid)$",
    re.IGNORECASE,
)

_PII_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "HF-PII-PATH",
        "path",
        re.compile(
            r"/(?:Users|home)/[A-Za-z0-9._-]+"
            r"|[A-Za-z]:[\\/]Users[\\/][A-Za-z0-9._-]+"
            r"|(?:/private)?/var/folders/[A-Za-z0-9_/.-]+"
        ),
    ),
    (
        "HF-PII-URI",
        "uri",
        re.compile(r"file:///(?:Users|home|[A-Za-z]:)/"),
    ),
    (
        "HF-PII-EMAIL",
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "HF-PII-UUID",
        "uuid",
        re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}"
            r"-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b"
        ),
    ),
    (
        "HF-PII-DRIVE",
        "drive",
        re.compile(
            r"https?://(?:docs|drive|sheets)\.google\.com/[^\s\"'<>)]+"
            r"|(?i:(?:doc_id|folder_id|sheet_id|spreadsheet_id|drive_id|file_id)"
            r"\s*[:=]\s*[\"']?(1[A-Za-z0-9_-]{24,60}))"
        ),
    ),
    (
        "HF-PII-TOKEN",
        "token",
        re.compile(
            r"ya29\.[A-Za-z0-9._-]+"
            r"|1//[A-Za-z0-9_-]{20,}"
            r"|AIza[0-9A-Za-z_-]{35}"
            r"|gh[pousr]_[A-Za-z0-9_]{36,}"
            r"|github_pat_[A-Za-z0-9_]{20,}"
            r"|sk-[A-Za-z0-9_-]{20,}"
            r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
        ),
    ),
)



def _line_starts(text: str) -> list[int]:
    starts = [0]
    idx = text.find("\n")
    while idx != -1:
        starts.append(idx + 1)
        idx = text.find("\n", idx + 1)
    return starts


def _offset_to_line_col(starts: list[int], offset: int) -> tuple[int, int]:
    line_idx = bisect_right(starts, offset) - 1
    return line_idx + 1, (offset - starts[line_idx]) + 1


ADVISORY_PII_RULES: frozenset[str] = frozenset({"HF-PII-UUID", "HF-PII-DRIVE"})
"""PII rule IDs emitted as advisory WARNING rather than hard ERROR by default.

UUIDs frequently appear in benign technical documentation (e.g. schema IDs,
fixture identifiers, or API examples), and Google Drive/Docs/Sheets URLs are
often intentional collaboration references rather than leaked credentials.
Keeping them in ``ADVISORY_PII_RULES`` surfaces them for human review without
blocking builds, while paths, ``file://`` URIs, emails, tokens, and custom
``extra_pii_patterns`` remain hard errors.
"""


def scan_pii(
    text: str,
    extra_patterns: Sequence[re.Pattern[str]] = (),
    *,
    allow_example_emails: bool = True,
    include_uuid: bool = True,
    include_drive: bool = True,
) -> list[PiiMatch]:
    """Scan text for PII, local paths, tokens, Drive IDs, UUIDs, and custom patterns.

    Set ``include_uuid=False`` or ``include_drive=False`` to skip the advisory
    ``HF-PII-UUID`` or ``HF-PII-DRIVE`` rules entirely.
    """
    starts = _line_starts(text)
    matches: list[PiiMatch] = []

    for rule_id, kind, pattern in _PII_RULES:
        if rule_id == "HF-PII-UUID" and not include_uuid:
            continue
        if rule_id == "HF-PII-DRIVE" and not include_drive:
            continue
        for m in pattern.finditer(text):
            matched = m.group(0)
            if rule_id == "HF-PII-UUID" and matched.lower() == _NIL_UUID:
                continue
            if (
                rule_id == "HF-PII-EMAIL"
                and allow_example_emails
                and _EXEMPT_EMAIL_DOMAIN_RE.search(matched)
            ):
                continue
            line, col = _offset_to_line_col(starts, m.start())
            matches.append(
                PiiMatch(
                    rule_id=rule_id,
                    kind=kind,
                    match_text=matched,
                    line=line,
                    col=col,
                    start=m.start(),
                    end=m.end(),
                )
            )

    for pattern in extra_patterns:
        for m in pattern.finditer(text):
            line, col = _offset_to_line_col(starts, m.start())
            matches.append(
                PiiMatch(
                    rule_id="HF-PII-EXTRA",
                    kind="extra",
                    match_text=m.group(0),
                    line=line,
                    col=col,
                    start=m.start(),
                    end=m.end(),
                )
            )

    matches.sort(key=lambda item: (item.start, item.rule_id))
    return matches
