"""Shared unittest helpers for optional dependency and binary gating."""

from __future__ import annotations

import importlib.util
import shutil
import sys
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)


def has_module(name: str) -> bool:
    """Return True if an importable Python module exists without importing it."""
    return importlib.util.find_spec(name) is not None


def skip_unless_module(name: str):
    """Unittest decorator skipping a test when Python module `name` is absent."""
    return unittest.skipUnless(has_module(name), f"optional module {name!r} is not installed")


def skip_unless_binary(name: str):
    """Unittest decorator skipping a test when executable `name` is not on PATH."""
    return unittest.skipUnless(shutil.which(name) is not None, f"binary {name!r} is not on PATH")
