#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

SCRATCH_DIR="$(mktemp -d "${TMPDIR:-/tmp}/hyperfocused-tests.XXXXXX")"
trap 'rm -rf "${SCRATCH_DIR}"' EXIT
export TMPDIR="${SCRATCH_DIR}"

export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="python3"
fi

"${PYTHON_BIN}" -B -m unittest discover -s tests/unit -t . -v
"${PYTHON_BIN}" -B -m unittest discover -s tests/integration -t . -v

if command -v ruff >/dev/null 2>&1; then
  ruff check src tests
fi
