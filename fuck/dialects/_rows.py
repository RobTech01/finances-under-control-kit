"""What the dialects share: the row loop, safe amounts, and ids for files without row ids."""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fuck.model import ParseResult, SkippedRow, Transaction, derive_tx_id


def first_line(sample: bytes) -> str:
    """Return the first line as text, without a BOM."""
    lines = sample.decode("utf-8-sig", errors="replace").splitlines()
    return lines[0] if lines else ""


def money(text: str) -> Decimal:
    """Return the amount. NaN and Infinity raise, because they poison every sum."""
    value = Decimal(text)
    if not value.is_finite():
        raise InvalidOperation(f"not a finite amount: {text!r}")
    return value


def flags(**on: bool) -> tuple[str, ...]:
    """Return the names of the quality flags that are on, in call order."""
    return tuple(name for name, is_on in on.items() if is_on)


def collect(rows: Iterable, to_tx: Callable[..., Transaction | str], raw: Callable[..., str] = repr) -> ParseResult:
    """Turn each row into a transaction or a counted skip. No row raises and none vanishes.

    to_tx returns the transaction, or the reason to skip the row.
    A cell that does not parse makes the row "malformed".
    """
    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []
    for row in rows:
        try:
            got = to_tx(row)
        except (InvalidOperation, ValueError):
            got = "malformed"
        if isinstance(got, str):
            skipped.append(SkippedRow(reason=got, raw=raw(row)))
        else:
            transactions.append(got)
    return ParseResult(transactions=transactions, skipped=tuple(skipped))


def parse_dicts(path: Path, to_tx: Callable[[dict], Transaction | str]) -> ParseResult:
    """Collect a comma CSV whose first line is the header."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return collect(csv.DictReader(fh), to_tx)


def filled(rows: Iterable[list[str]]) -> Iterator[list[str]]:
    """Drop empty lines and lines of blank cells."""
    return (row for row in rows if any(cell.strip() for cell in row))


def numbered_ids() -> Callable[..., str]:
    """Return a tx_id function for one file whose rows carry no id.

    The id hashes the given fields plus a repeat counter.
    So identical rows stay apart, and a second export gives the same ids.
    Known limit: when two files split one day, identical rows in both parts collapse.
    """
    seen: Counter[tuple[str, ...]] = Counter()

    def tx_id(*fields: str) -> str:
        n = seen[fields]
        seen[fields] += 1
        return derive_tx_id(*fields, str(n))

    return tx_id
