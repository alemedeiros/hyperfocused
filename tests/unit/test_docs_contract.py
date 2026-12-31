"""Plugin manifest, skills frontmatter, doc coverage, and relative link checks."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from urllib.parse import unquote

import tests._support  # noqa: F401
from hyperfocused.cli import SUBCOMMANDS
from hyperfocused.presets.schema import list_presets

REPO_ROOT = Path(__file__).resolve().parents[2]

ALLOWED_PLUGIN_FIELDS = frozenset(
    {
        "name",
        "displayName",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "logo",
        "suggestedPrompts",
        "commands",
        "hooks",
        "mcpServers",
    }
)

REQUIRED_PLUGIN_FIELDS = frozenset({"name", "displayName", "version", "description", "logo"})

_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise AssertionError("SKILL.md missing leading YAML frontmatter fence '---'")
    end = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end == -1:
        raise AssertionError("SKILL.md missing closing YAML frontmatter fence '---'")
    data: dict[str, str] = {}
    for line in lines[1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        data[key.strip()] = val.strip().strip('"').strip("'")
    return data


def _strip_fenced_code_and_inline_code(text: str) -> str:
    out_lines: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        if fence_char:
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = ""
                fence_len = 0
            continue
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            continue
        # Replace inline code spans so example markdown syntax isn't checked as a real link.
        out_lines.append(re.sub(r"`[^`]*`", "", line))
    return "\n".join(out_lines)


class TestDocsContract(unittest.TestCase):
    def test_plugin_manifest_and_layout(self) -> None:
        manifest_path = REPO_ROOT / "plugin.json"
        self.assertTrue(manifest_path.is_file(), "plugin.json missing")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)

        missing_keys = REQUIRED_PLUGIN_FIELDS - set(data.keys())
        self.assertEqual(missing_keys, set(), f"Missing required plugin.json fields: {missing_keys}")
        extra_keys = set(data.keys()) - ALLOWED_PLUGIN_FIELDS
        self.assertEqual(extra_keys, set(), f"Disallowed plugin.json top-level fields: {extra_keys}")
        self.assertNotIn("skills", data, "plugin.json must omit 'skills'")

        logo = data.get("logo")
        self.assertIsInstance(logo, str)
        self.assertTrue(logo)
        self.assertTrue((REPO_ROOT / logo).is_file(), f"plugin.json logo missing on disk: {logo}")

    def test_skills_frontmatter_structural_validity(self) -> None:
        skills_dir = REPO_ROOT / "skills"
        skill_files = sorted(skills_dir.glob("*/SKILL.md"))
        self.assertTrue(skill_files, "Expected at least one skills/*/SKILL.md")
        for skill_md in skill_files:
            text = skill_md.read_text(encoding="utf-8")
            fm = _parse_frontmatter(text)
            self.assertEqual(
                fm.get("name"),
                skill_md.parent.name,
                f"{skill_md.relative_to(REPO_ROOT)} frontmatter name must match directory name",
            )
            desc = fm.get("description", "")
            self.assertTrue(desc, f"{skill_md.relative_to(REPO_ROOT)} missing frontmatter description")

    def test_subcommands_and_presets_documented_in_readme_and_skills(self) -> None:
        expected_subcommands = frozenset(SUBCOMMANDS.keys())
        expected_presets = frozenset(list_presets())
        self.assertTrue(expected_subcommands)
        self.assertTrue(expected_presets)

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        skills_text = "\n".join(
            p.read_text(encoding="utf-8") for p in sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        )

        for cmd in sorted(expected_subcommands):
            self.assertIn(cmd, readme_text, f"Subcommand {cmd!r} missing from README.md")
            self.assertIn(cmd, skills_text, f"Subcommand {cmd!r} missing from skills/*/SKILL.md")

        for slug in sorted(expected_presets):
            self.assertIn(slug, readme_text, f"Preset {slug!r} missing from README.md")
            self.assertIn(slug, skills_text, f"Preset {slug!r} missing from skills/*/SKILL.md")

    def test_internal_relative_markdown_links_resolve(self) -> None:
        optional_roots = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "QUICKSTART.md",
            REPO_ROOT / "AGENTS.md",
            REPO_ROOT / "GEMINI.md",
        ]
        doc_files = [
            *[p for p in optional_roots if p.is_file()],
            *sorted((REPO_ROOT / "skills").rglob("*.md")),
        ]
        broken: list[str] = []
        for doc_path in doc_files:
            cleaned = _strip_fenced_code_and_inline_code(doc_path.read_text(encoding="utf-8"))
            for match in _MD_LINK_RE.finditer(cleaned):
                raw_target = match.group(1).strip()
                if not raw_target:
                    continue
                target = raw_target.split()[0].strip("<>")
                if target.startswith(("#", "http://", "https://", "mailto:", "tel:", "data:")):
                    continue
                if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
                    continue
                path_part = unquote(target.split("#", 1)[0].split("?", 1)[0])
                if not path_part:
                    continue
                resolved = (doc_path.parent / path_part).resolve()
                if not resolved.exists():
                    broken.append(
                        f"{doc_path.relative_to(REPO_ROOT)} -> {raw_target} (missing {resolved})"
                    )
        self.assertEqual(broken, [], "Broken relative Markdown links:\n" + "\n".join(broken))


if __name__ == "__main__":
    unittest.main()
