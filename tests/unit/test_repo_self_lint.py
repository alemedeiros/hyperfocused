"""Repository self-lint for PII, local paths, Drive IDs, and secrets."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

import tests._support  # noqa: F401
from hyperfocused.qa.pii import scan_pii

REPO_ROOT = Path(__file__).resolve().parents[2]
_BINARY_SUFFIXES = frozenset({".ttf", ".otf", ".png", ".jpg", ".jpeg", ".webp", ".pdf", ".ico"})

# Narrow exact-match exemption ONLY for the regex definition in qa/pii.py itself.
# The rest of qa/pii.py is still fully scanned so any real leak added there fails CI.
_PII_PY_ALLOWED_MATCHES = frozenset(
    {
        ("HF-PII-TOKEN", "-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    }
)


def _tracked_text_files() -> list[Path]:
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    files: list[Path] = []
    for raw in proc.stdout.split(b"\x00"):
        if not raw:
            continue
        rel = Path(raw.decode("utf-8"))
        if rel.suffix.lower() in _BINARY_SUFFIXES:
            continue
        full = REPO_ROOT / rel
        if full.is_file():
            files.append(rel)
    return files


class TestRepoSelfLint(unittest.TestCase):
    def test_tracked_files_contain_no_pii_or_secrets(self) -> None:
        violations: list[str] = []
        for rel in _tracked_text_files():
            raw = (REPO_ROOT / rel).read_bytes()
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8", errors="replace")
            rel_posix = rel.as_posix()
            for match in scan_pii(text, allow_example_emails=True):
                if rel_posix == "src/hyperfocused/qa/pii.py" and (
                    match.rule_id,
                    match.match_text,
                ) in _PII_PY_ALLOWED_MATCHES:
                    continue
                violations.append(
                    f"{rel_posix}:{match.line}:{match.col} [{match.rule_id}] {match.match_text}"
                )
        self.assertEqual(violations, [], "PII/secret/local-path findings:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
