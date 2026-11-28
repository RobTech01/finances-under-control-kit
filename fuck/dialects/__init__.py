"""Dialect registry: sniff a sample, then dispatch to its parser.

Registry-only knowledge lives here -- explicit, no magic (no
auto-discovery or plugin scanning). Per-source parsing rules live in
each dialect module (fuck/dialects/revolut.py, ...). Error handling
follows one rule: an unknown or changed dialect must name the file and show
a format report rather than fail silently or guess a mapping.

The format report (format_report) is what a new format needs and is safe
to share: the header line as it is, each other value replaced by its
shape (a letter becomes "a", a digit becomes "9"), XML element names
kept and their text masked. The header is the first line without a
digit that has three or more fields; lines above it (account holder,
account number) are masked like data. A reader must still look the
report over before sending it: a text line with three fields above the
real header would be kept as it is.
"""

from __future__ import annotations

import re
import types
from pathlib import Path

from fuck.dialects import camt, paypal, revolut, tr
from fuck.model import ParseResult

SNIFF_BYTES = 4096
PREVIEW_LINES = 8  # enough to reach a header that sits below a few account lines
PREVIEW_CHARS = 600  # counts decoded characters, not bytes
_HEADER_FIELDS = 3

REGISTRY: dict[str, types.ModuleType] = {
    "revolut": revolut,
    "camt": camt,
    "tr": tr,
    "paypal": paypal,
}


def labels() -> list[str]:
    """The user-facing format names, in registry order: the one list every text builds from."""
    return [dialect.INFO.label for dialect in REGISTRY.values()]


class UnknownDialectError(Exception):
    """Message names the file and carries its format report (line- and length-capped)."""


def _mask(text: str) -> str:
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "a", text))


def format_report(sample: bytes) -> str:
    """The first lines of a file with every value masked; see the module docstring."""
    lines, header_kept = [], False
    for line in sample.decode("utf-8", errors="replace").splitlines()[:PREVIEW_LINES]:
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
            message = (f"Unrecognized dialect for {path.name}; "
                       f"format report (values masked, safe to share):\n{report}")
        else:
            message = f"Unrecognized dialect for {path.name}"
        raise UnknownDialectError(message)

    return REGISTRY[name].parse(path)
