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
It is safe to share.
It keeps the header line as it is.
It replaces each other value by its shape: a letter becomes "a" and a
digit becomes "9".
It keeps XML element names and masks their text.
The header is the first line without a digit that has three or more
fields.
Lines above it (account holder, account number) are masked like data.
A reader must still look the report over before sending it.
A text line with three fields above the real header would stay as it is.
"""

from __future__ import annotations

import re
import types
from pathlib import Path

from fuck.dialects import camt, dkb, n26, paypal, revolut, tr
from fuck.model import ParseResult

SNIFF_BYTES = 4096
PREVIEW_LINES = 8  # Enough to reach a header that sits below a few account lines.
PREVIEW_CHARS = 600  # Counts decoded characters, not bytes.
_HEADER_FIELDS = 3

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


def format_report(sample: bytes) -> str:
    """Return the first lines of a file with every value masked. See the module docstring."""
    lines, header_kept = [], False
    for line in sample.decode("utf-8-sig", errors="replace").splitlines()[:PREVIEW_LINES]:
        if line.lstrip().startswith("<"):
            line = re.sub(r">([^<]+)<", lambda m: f">{_mask(m.group(1))}<", line)
        elif (not header_kept and not re.search(r"\d", line)
              and max(line.count(d) for d in ";,\t|") >= _HEADER_FIELDS - 1):
            header_kept = True
        else:
            line = _mask(line)
        lines.append(line)
    report = "\n".join(lines)
    return report[:PREVIEW_CHARS] + " [truncated]" if len(report) > PREVIEW_CHARS else report


def sniff(sample: bytes) -> str | None:
    for name, dialect in REGISTRY.items():
        if dialect.sniffs(sample):
            return name
    return None


def parse_file(path: Path) -> ParseResult:
    with open(path, "rb") as fh:
        sample = fh.read(SNIFF_BYTES)

    name = sniff(sample)
    if name is None:
        report = format_report(sample)
        if report.strip():
            message = (f"Unrecognized format for {path.name}. "
                       f"Format report (values masked, safe to share):\n{report}")
        else:
            message = f"Unrecognized format for {path.name}"
        raise UnknownDialectError(message)

    return REGISTRY[name].parse(path)
