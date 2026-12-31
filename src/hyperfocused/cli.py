"""Thin lazy CLI dispatcher for hyperfocused subcommands."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence
from types import ModuleType

from hyperfocused import __version__
from hyperfocused.models import ExitCode

SUBCOMMANDS: dict[str, str] = {
    "init": "hyperfocused.init_cmd",
    "doctor": "hyperfocused.doctor",
    "lint": "hyperfocused.qa.lint",
    "audit-theme": "hyperfocused.qa.theme_audit",
    "render": "hyperfocused.render.cmd",
    "audit-pdf": "hyperfocused.qa.pdf_audit",
    "probe-urls": "hyperfocused.qa.url_probe",
    "illustrate": "hyperfocused.illustrate.cli_cmd",
    "publish": "hyperfocused.publish.local",
}


def _build_base_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hyperfocused",
        description="Research, verify, illustrate, and publish multi-audience technical guides.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument("--manifest", default=None, help="Path to hyperfocused.toml manifest.")
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument("-q", "--quiet", action="store_true", help="Suppress non-error output.")
    verbosity.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging.")
    return parser


def _load_subcommand(name: str) -> ModuleType:
    return importlib.import_module(SUBCOMMANDS[name])


def _extract_subcommand(argv: Sequence[str]) -> str | None:
    """Find the first positional token after known global flags."""
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            return None
        if token == "--manifest":
            skip_next = True
            continue
        if token.startswith("--manifest="):
            continue
        if token in {"-h", "--help", "--version", "--json", "-q", "--quiet", "-v", "--verbose"}:
            continue
        if token.startswith("-"):
            continue
        return token
    return None


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    selected = _extract_subcommand(args_list)
    wants_root_help = (
        selected is None
        or "-h" in args_list[: args_list.index(selected)]
        or "--help" in args_list[: args_list.index(selected)]
    )

    parser = _build_base_parser()
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    loaded: dict[str, ModuleType] = {}

    if not wants_root_help and selected in SUBCOMMANDS:
        try:
            mod = _load_subcommand(selected)
        except (ImportError, ModuleNotFoundError) as exc:
            sys.stderr.write(
                f"hyperfocused: subcommand {selected!r} is unavailable: {exc}\n"
            )
            return int(ExitCode.MISSING_DEP)
        mod.add_parser(subparsers)
        loaded[selected] = mod
    else:
        for name in SUBCOMMANDS:
            try:
                mod = _load_subcommand(name)
            except (ImportError, ModuleNotFoundError):
                continue
            mod.add_parser(subparsers)
            loaded[name] = mod

    args = parser.parse_args(args_list)
    if args.command is None:
        parser.print_help()
        return int(ExitCode.OK)

    target = loaded.get(args.command)
    if target is None:
        sys.stderr.write(f"hyperfocused: unknown or unavailable subcommand {args.command!r}\n")
        return int(ExitCode.USAGE)

    return int(target.run(args))
