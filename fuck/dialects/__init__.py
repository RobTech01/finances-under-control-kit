"""Dialect registry: sniff a sample, then dispatch to its parser.

Only registry knowledge lives here.
It is explicit, with no magic: no auto-discovery and no plugin scanning.
Per-source parsing rules live in each dialect module
(fuck/dialects/revolut.py, ...).
Error handling follows one rule.
An unknown or changed dialect must name the file and show a format
report.
It must never fail silently or guess a mapping.

The format report (format_report) is what a new format needs.
It keeps the header line as it is.
It replaces each other value by its shape: a letter becomes "a" and a
digit becomes "9".
It keeps XML element names and masks their text.
The header is the first wide text line that a data row follows (see
_is_header).
Lines above it (account holder, account number) are masked like data.
A reader must still look the report over before sending it: the rule
is a guess about the file, not a proof.
"""

from __future__ import annotations

import csv
import re
import types
from pathlib import Path

from fuck.dialects import camt, dkb, n26, paypal, revolut, tr
from fuck.model import ParseResult

SNIFF_BYTES = 4096
PREVIEW_LINES = 8  # Enough to reach a header that sits below a few account lines.
PREVIEW_CHARS = 600  # Counts decoded characters, not bytes.
_HEADER_FIELDS = 5

REGISTRY: dict[str, types.ModuleType] = {
    "revolut": revolut,
    "camt": camt,
    "tr": tr,
    "paypal": paypal,
    "dkb": dkb,
    "n26": n26,
}


def labels() -> list[str]:
    """Return the user-facing format names in registry order.

    Every text builds from this one list.
    """
    return [dialect.INFO.label for dialect in REGISTRY.values()]


class UnknownDialectError(Exception):
    """The message names the file and carries its format report (capped by lines and length)."""


def _mask(text: str) -> str:
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "a", text))


def _is_header(line: str, after: list[str]) -> bool:
    """Tell if a line is the column header: wide text that a data row follows.

    A header has no digit and at least _HEADER_FIELDS fields. The next
    line that is not blank has the same number of fields and holds a
    digit. An account holder line fails this test: it is narrow, or no
    data row of the same width follows it.
    """
    if re.search(r"\d", line):
        return False
    delimiter = max(";,\t|", key=line.count)
    if line.count(delimiter) < _HEADER_FIELDS - 1:
        return False
    following = next((row for row in after if row.strip()), "")
    return following.count(delimiter) == line.count(delimiter) and bool(re.search(r"\d", following))


def format_report(sample: bytes) -> str:
    """Return the first lines of a file with every value masked. See the module docstring."""
    rows = sample.decode("utf-8-sig", errors="replace").splitlines()[:PREVIEW_LINES]
    lines, header_kept = [], False
    for n, line in enumerate(rows):
        if line.lstrip().startswith("<"):
            line = re.sub(r">([^<]+)<", lambda m: f">{_mask(m.group(1))}<", line)
        elif not header_kept and _is_header(line, rows[n + 1:]):
            header_kept = True
        else:
            line = _mask(line)
        lines.append(line)
    report = "\n".join(lines)
    return report[:PREVIEW_CHARS] + " [truncated]" if len(report) > PREVIEW_CHARS else report


def sniff(sample: bytes) -> str | None:
    for name, dialect in REGISTRY.items():
        try:
            if dialect.sniffs(sample):
                return name
        except csv.Error:  # Python 3.10 raises on a NUL byte: a binary file is no export.
            continue
    return None


def parse_file(path: Path) -> ParseResult:
    with open(path, "rb") as fh:
        sample = fh.read(SNIFF_BYTES)

    name = sniff(sample)
    if name is None:
        report = format_report(sample)
        if report.strip():
            message = (f"Unrecognized format for {path.name}. "
                       f"Format report (values masked, read it before you share it):\n{report}")
        else:
            message = f"Unrecognized format for {path.name}"
        raise UnknownDialectError(message)

    return REGISTRY[name].parse(path)
