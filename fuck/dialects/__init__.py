"""Dialect registry: sniff a sample, then dispatch to its parser.

An unknown file is never guessed at. It raises an error with a format report,
which shows what a new dialect needs and masks every value.
"""

from __future__ import annotations

import csv
import re
import types
from dataclasses import replace
from pathlib import Path

from fuck.dialects import camt, dkb, n26, paypal, revolut, tr
from fuck.model import ParseResult

SNIFF_BYTES = 4096
PREVIEW_LINES = 8  # Enough to reach a header that sits below a few account lines.
PREVIEW_CHARS = 600  # Counts decoded characters, not bytes.
_HEADER_FIELDS = 5
# A tag up to its ">" or the end of the line. What follows is text, closed or not.
_TAG = re.compile(r"(<[/?]?[\w:.-]+)(?=[\s/?>]|$)([^<>]*)|<|[^<]+")
_ATTRIBUTE = re.compile(r"""(\s([\w:.-]+)=)("[^"]*"|'[^']*')|\s|\S+""")
_SCHEMA = re.compile(r"xmlns(:.+)?|version|encoding|standalone|Ccy|.+:schemaLocation")  # These name the format.

REGISTRY: dict[str, types.ModuleType] = {
    "revolut": revolut,
    "camt": camt,
    "tr": tr,
    "paypal": paypal,
    "dkb": dkb,
    "n26": n26,
}


def labels() -> list[str]:
    """Return the user-facing format names in registry order."""
    return [dialect.INFO.label for dialect in REGISTRY.values()]


class UnknownDialectError(Exception):
    """The message names the file and carries its format report."""


def _mask(text: str) -> str:
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "a", text))


def _mask_attribute(m: re.Match[str]) -> str:
    if not m[1]:
        return _mask(m[0])
    return m[0] if _SCHEMA.fullmatch(m[2]) else m[1] + _mask(m[3])


def _mask_markup(line: str) -> str:
    """Keep the element and attribute names and the schema. Mask the rest."""
    return _TAG.sub(lambda m: m[1] + _ATTRIBUTE.sub(_mask_attribute, m[2]) if m[1] else _mask(m[0]), line)


def _is_header(line: str, after: list[str]) -> bool:
    """Tell if a line is the column header.

    A header is wide, has no digit, and the next filled line is a row of the same width with a digit.
    An account holder line fails this test, so the report masks it.
    """
    if re.search(r"\d", line):
        return False
    delimiter = max(";,\t|", key=line.count)
    if line.count(delimiter) < _HEADER_FIELDS - 1:
        return False
    following = next((row for row in after if row.strip()), "")
    return following.count(delimiter) == line.count(delimiter) and bool(re.search(r"\d", following))


def format_report(sample: bytes) -> str:
    """Return the first lines of a file with every value masked: "a" for a letter, "9" for a digit.

    Only the header line, the XML names and the XML schema stay readable.
    The header rule is a guess, so a person must read the report before sharing it.
    """
    rows = sample.decode("utf-8-sig", errors="replace").splitlines()[:PREVIEW_LINES]
    lines, header_kept = [], False
    for n, line in enumerate(rows):
        if line.lstrip().startswith("<"):
            line = _mask_markup(line)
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
        message, report = f"Unrecognized format for {path.name}", format_report(sample)
        if report.strip():
            message += f". Format report (values masked, read it before you share it):\n{report}"
        raise UnknownDialectError(message)

    return replace(REGISTRY[name].parse(path), dialect=name)
