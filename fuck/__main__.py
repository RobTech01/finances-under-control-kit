"""Command line: python -m fuck audit [--html OUT] <file-or-folder>...

This module owns argv, output streams and exit codes.
Exit 0: the page goes to stdout.
Exit 1: no transactions found.
Exit 2: usage error, an unreadable file, or an unwritable --html path.
An unwritable path prints "fuck audit: cannot write <path>" on stderr
and no page.
With --html OUT, the audit becomes a static window-style HTML page
(fuck/view.py) and is not printed.
The file is owner-only because it holds bank data.
"""

from __future__ import annotations

import os
import sys

if sys.version_info < (3, 10):  # before any import that needs 3.10 syntax
    raise SystemExit(f"fuck needs Python 3.10 or newer. This is {sys.version_info[0]}.{sys.version_info[1]}."
                     " See the README.")

from pathlib import Path

from fuck import dialects, view
from fuck.audit import InputError, audit
from fuck.report import plural, render

_LABELS = dialects.labels()
USAGE = f"""\
usage: python -m fuck audit [--html OUT] <file-or-folder>...
Reads {", ".join(_LABELS[:-1])} and {_LABELS[-1]}
exports and prints a one-page audit to stdout.
--html OUT writes the audit as a window page instead.
example: python -m fuck audit exports/2026-09/"""


def _args(args: list[str]) -> tuple[str | None, list[str]] | None:
    """(html path, paths) from the audit arguments; None when they do not parse."""
    html_out, paths = None, []
    it = iter(args)
    for arg in it:
        if arg == "--html":
            html_out = next(it, None)
            if not html_out:  # missing or empty
                return None
        elif arg.startswith("--"):
            return None
        else:
            paths.append(arg)
    return (html_out, paths) if paths else None


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "audit" or (parsed := _args(argv[1:])) is None:
        print(USAGE, file=sys.stderr)
        return 2
    html_out, paths = parsed
    try:
        result = audit([Path(arg) for arg in paths])
    except InputError as e:
        n = plural(len(e.failures), "file")
        print(f"fuck audit: cannot read {n}. No page printed.", file=sys.stderr)
        for failure in e.failures:
            print(f"\n{failure}", file=sys.stderr)
        print("\nFix or remove these files and run again. "
              "Unzip a ZIP from your bank first.", file=sys.stderr)
        return 2
    if result.rows == 0:
        print(f"no transactions found in {plural(len(result.files), 'file')}", file=sys.stderr)
        return 1
    if html_out:
        return _write_html(html_out, view.html(result))
    print(render(result), end="")
    return 0


def _write_html(path: str, page: str) -> int:
    """Write the page owner-only (fchmod covers a file that already exists; a symlink is refused) and print its path."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(fd, 0o600)
            f.write(page)
    except OSError as e:
        print(f"fuck audit: cannot write {path}: {e.strerror}", file=sys.stderr)
        return 2
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
