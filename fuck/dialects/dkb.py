"""DKB CSV dialect, 2023 layout.

The format comes from two public importers.
No real file was read, so the format stays unchecked.
The file is UTF-8 with a BOM and its fields are quoted.
The delimiter is a comma or a semicolon.
The parser reads it from the header line.
A few lines stand above the header.
One of them names the account type and the IBAN.
The parser finds the header by its exact field names.
It scans only the first lines.

Dates are dd.mm.yy or dd.mm.yyyy and amounts use the German style.
There is no currency column, so every row is EUR.
"Umsatztyp" says which party column names the payee.
A credit names the payer, and a debit names the payee.
The file has no row id.
So a hash of all fields plus a repeat counter makes the tx_id.
The counter keeps two identical rows of one file apart.
The hash stays the same across runs.

A row that does not fit the expected shape becomes a skipped row.
Its reason is "malformed".
The parser never guesses a number or a date.
A status other than "Gebucht" skips the row with "state=<status>".
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

from fuck.model import Format, ParseResult, SkippedRow, Transaction, derive_tx_id

HEADER = ["Buchungsdatum", "Wertstellung", "Status", "Zahlungspflichtige*r", "Zahlungsempfänger*in",
          "Verwendungszweck", "Umsatztyp", "IBAN", "Betrag (€)", "Gläubiger-ID", "Mandatsreferenz",
          "Kundenreferenz"]

INFO = Format("DKB CSV", checked=False)

SCAN_LINES = 10  # The header stands within the first lines.
_DELIMITERS = (",", ";")
# Where an IBAN may start: two capitals and two digits, with no letter or digit before.
_IBAN_START = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}")
_IBAN_LENGTHS = range(15, 35)
_DATE = re.compile(r"(\d\d)\.(\d\d)\.(\d\d|\d{4})")
# An optional minus, digits in dot-groups of three or plain, then a decimal comma.
# English-style numbers do not match, so they fail loudly.
_AMOUNT = re.compile(r"-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?")
_BOOKED = "Gebucht"


def _header_delimiter(text: str) -> str | None:
    """Return the delimiter of the header line, or None when no line is the header."""
    for line in text.splitlines()[:SCAN_LINES]:
        for delimiter in _DELIMITERS:
            if next(csv.reader([line], delimiter=delimiter), None) == HEADER:
                return delimiter
    return None


def sniffs(sample: bytes) -> bool:
    # utf-8-sig strips a leading UTF-8 BOM if present.
    return _header_delimiter(sample.decode("utf-8-sig", errors="replace")) is not None


def _amount(text: str) -> Decimal:
    """Return the amount of a cell like "-1.234,56 €".

    The shape guard runs first.
    Any other number style raises ValueError.
    """
    cell = text.strip().removesuffix("€").strip()
    if not _AMOUNT.fullmatch(cell):
        raise ValueError(f"not a German amount: {text!r}")
    return Decimal(cell.replace(".", "").replace(",", "."))


def _day(text: str) -> date:
    """Return the date of a dd.mm.yy or dd.mm.yyyy cell."""
    match = _DATE.fullmatch(text.strip())
    if match is None:
        raise ValueError(f"not a dd.mm.yy date: {text!r}")
    day, month, year = (int(g) for g in match.groups())
    # A two-digit year means 20yy.
    return date(year if year >= 100 else 2000 + year, month, day)


def _iban_in(text: str) -> str | None:
    """Return the first IBAN in the text, with or without spaces.

    A candidate grows one word at a time.
    It counts as an IBAN at the first length from 15 to 34 whose check digits are right.
    So a word after the IBAN never joins it.
    """
    for start in _IBAN_START.finditer(text):
        words = re.findall(r"[A-Za-z0-9]+", text[start.start():])
        compact = ""
        for word in words:
            compact += word
            if len(compact) > _IBAN_LENGTHS[-1]:
                break
            if len(compact) in _IBAN_LENGTHS and _checksum_ok(compact):
                return compact
    return None


def _checksum_ok(iban: str) -> bool:
    """Check the mod-97 check digits of an IBAN."""
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _account_iban(lines: list[list[str]]) -> str | None:
    """Return the first IBAN found in the cells above the header.

    A cell may hold a label as well, such as "IBAN: DE12 ...".
    """
    for row in lines:
        for field in row:
            if found := _iban_in(field):
                return found
    return None


def parse(path: Path) -> ParseResult:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        text = fh.read()
    delimiter = _header_delimiter(text)
    if delimiter is None:
        raise ValueError(f"no DKB header line in the first {SCAN_LINES} lines of {path.name}")

    rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    above: list[list[str]] = []
    for row in rows:
        if row == HEADER:
            break
        above.append(row)
    iban = _account_iban(above)
    account = f"DKB {iban[-4:]}" if iban else "DKB"

    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []
    # Counts repeats of one row within this file only.
    repeats: Counter[tuple[str, ...]] = Counter()

    for row in rows:
        if not any(cell.strip() for cell in row):
            continue  # An empty line or a line of blank cells.
        if len(row) != len(HEADER):
            skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
            continue
        cells = dict(zip(HEADER, (c.strip() for c in row)))
        status = cells["Status"]
        if status and status != _BOOKED:
            skipped.append(SkippedRow(reason=f"state={status}", raw=repr(row)))
            continue

        kind = cells["Umsatztyp"]
        try:
            if status != _BOOKED or kind not in ("Eingang", "Ausgang"):
                raise ValueError(f"unexpected status or type: {status!r}, {kind!r}")
            amount = _amount(cells["Betrag (€)"])
            if (kind == "Eingang" and amount < 0) or (kind == "Ausgang" and amount > 0):
                raise ValueError("the type and the sign of the amount disagree")
            booked_date = _day(cells["Buchungsdatum"])
        except ValueError:
            skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
            continue

        # No row id exists.
        # So the id hashes every field of the row, with a counter for repeats.
        fields = ("dkb", iban or "", *row)
        tx_id = derive_tx_id(*fields, str(repeats[fields]))
        repeats[fields] += 1

        credit = kind == "Eingang"
        transactions.append(
            Transaction(
                source="dkb",
                account=account,
                booked_date=booked_date,
                amount_eur=amount,
                currency="EUR",
                raw_amount=cells["Betrag (€)"],
                payee_raw=cells["Zahlungspflichtige*r" if credit else "Zahlungsempfänger*in"],
                tx_id=tx_id,
                memo=cells["Verwendungszweck"],
                booking_type=kind,
                mandate_ref=cells["Mandatsreferenz"] or None,
                creditor_id=cells["Gläubiger-ID"] or None,
                account_iban=iban,
                counterparty_iban=cells["IBAN"].replace(" ", "") or None,
            )
        )

    return ParseResult(transactions=transactions, skipped=tuple(skipped))
