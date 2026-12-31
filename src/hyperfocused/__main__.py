"""Module entrypoint with Python 3.11+ version guard."""

import sys

if sys.version_info < (3, 11):  # noqa: UP036
    sys.stderr.write(
        "hyperfocused requires Python 3.11 or newer (found {}.{}.{}).\n"
        "Install Python 3.11+ or run via the plugin .venv and try again.\n"
        .format(*sys.version_info[:3])
    )
    raise SystemExit(3)

from hyperfocused.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
