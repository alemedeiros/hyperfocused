"""`hyperfocused init` subcommand for scaffolding a project manifest and starter doc."""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from importlib import resources
from pathlib import Path
from string import Template

from hyperfocused.manifest import MANIFEST_FILENAME, ManifestError, _validate_single_component
from hyperfocused.models import ExitCode


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "init",
        help="Initialize a new hyperfocused.toml manifest and starter document.",
    )
    parser.add_argument(
        "dir",
        nargs="?",
        default=".",
        help="Target project directory (default: current directory).",
    )
    parser.add_argument("--slug", default="", help="Project slug (single path component).")
    parser.add_argument("--title", default="", help="Project title.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing manifest and starter files.",
    )
    parser.add_argument(
        "--curiosities",
        action="store_true",
        help="Scaffold a curiosities/ directory and example edition block.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def _load_template(name: str) -> Template:
    ref = resources.files("hyperfocused.templates").joinpath(name)
    return Template(ref.read_text(encoding="utf-8"))


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def run(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir).resolve()
    raw_slug = args.slug or target_dir.name
    try:
        slug = _validate_single_component(raw_slug, "--slug")
    except ManifestError as exc:
        sys.stderr.write(f"hyperfocused init: {exc}\n")
        return int(ExitCode.USAGE)

    title = args.title or slug.replace("-", " ").replace("_", " ").title()
    manifest_path = target_dir / MANIFEST_FILENAME

    if manifest_path.exists() and not args.force:
        msg = f"{manifest_path} already exists (pass --force to overwrite)"
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": msg}))
        else:
            sys.stderr.write(f"hyperfocused init: {msg}\n")
        return int(ExitCode.FAIL)

    baseline_date = datetime.date.today().isoformat()
    curiosities_block = ""
    if args.curiosities:
        curiosities_block = (
            '\n[[curiosities]]\n'
            'id = "curiosity-brief"\n'
            'title = "Curiosity Brief"\n'
            'preset = "dyslexia-zine"\n'
            'source_dir = "curiosities/brief"\n'
            'chapters = ["chapter-01.md"]\n'
            'booklet_filename = "curiosity-brief.pdf"\n'
        )

    manifest_tmpl = _load_template("hyperfocused.toml.tmpl")
    doc_tmpl = _load_template("document.md.tmpl")

    target_dir.mkdir(parents=True, exist_ok=True)
    docs_dir = target_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "assets").mkdir(parents=True, exist_ok=True)
    (target_dir / "profiles").mkdir(parents=True, exist_ok=True)

    rendered_manifest = (
        manifest_tmpl.substitute(
            slug=_toml_escape(slug),
            title=_toml_escape(title),
            baseline_date=baseline_date,
            curiosities_block=curiosities_block,
        ).rstrip("\n")
        + "\n"
    )
    manifest_path.write_text(rendered_manifest, encoding="utf-8")

    guide_path = docs_dir / "guide.md"
    created_files = [str(manifest_path)]
    if not guide_path.exists() or args.force:
        guide_path.write_text(
            doc_tmpl.substitute(title=title, slug=slug, baseline_date=baseline_date),
            encoding="utf-8",
        )
        created_files.append(str(guide_path))

    if args.curiosities:
        brief_dir = target_dir / "curiosities" / "brief"
        brief_dir.mkdir(parents=True, exist_ok=True)
        chapter_path = brief_dir / "chapter-01.md"
        if not chapter_path.exists() or args.force:
            chapter_path.write_text(
                doc_tmpl.substitute(
                    title=f"{title} — Chapter 1",
                    slug=slug,
                    baseline_date=baseline_date,
                ),
                encoding="utf-8",
            )
            created_files.append(str(chapter_path))

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "ok": True,
                    "slug": slug,
                    "title": title,
                    "manifest": str(manifest_path),
                    "files": created_files,
                }
            )
        )
    elif not getattr(args, "quiet", False):
        print(f"Initialized {manifest_path} (slug={slug})")
    return int(ExitCode.OK)
