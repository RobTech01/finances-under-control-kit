"""DKB CSV dialect, 2023 layout, taken from two public importers.

A few lines stand above the header, and one of them holds the IBAN of the account.
The delimiter is a comma or a semicolon.
There is no currency column, so every row is EUR.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal
from itertools import takewhile
from pathlib import Path

from fuck.dialects._rows import collect, filled, numbered_ids
from fuck.model import Format, ParseResult, Transaction

INFO = Format("DKB CSV", checked=False)

HEADER = ["Buchungsdatum", "Wertstellung", "Status", "Zahlungspflichtige*r", "Zahlungsempfänger*in",
          "Verwendungszweck", "Umsatztyp", "IBAN", "Betrag (€)", "Gläubiger-ID", "Mandatsreferenz",
          "Kundenreferenz"]
SCAN_LINES = 10  # The header stands within the first lines.

# Two capitals and two digits, with no letter or digit before.
_IBAN_START = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}")
_IBAN_LENGTHS = range(15, 35)
_DATE = re.compile(r"(\d\d)\.(\d\d)\.(\d\d|\d{4})")
# Digits plain or in dot-groups of three, then a decimal comma. English numbers do not match.
_AMOUNT = re.compile(r"-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?")


def _header_delimiter(text: str) -> str | None:
    """Return the delimiter of the header line, or None when no line is the header."""
    for line in text.splitlines()[:SCAN_LINES]:
        for delimiter in (",", ";"):
            if next(csv.reader([line], delimiter=delimiter), None) == HEADER:
                return delimiter
    return None


def sniffs(sample: bytes) -> bool:
    return _header_delimiter(sample.decode("utf-8-sig", errors="replace")) is not None


def _amount(text: str) -> Decimal:
    cell = text.removesuffix("€").strip()
    if not _AMOUNT.fullmatch(cell):
        raise ValueError(f"not a German amount: {text!r}")
    return Decimal(cell.replace(".", "").replace(",", "."))


def _day(text: str) -> date:
    match = _DATE.fullmatch(text)
    if match is None:
        raise ValueError(f"not a dd.mm.yy date: {text!r}")
    day, month, year = map(int, match.groups())
    return date(year if year >= 100 else 2000 + year, month, day)


def _checksum_ok(iban: str) -> bool:
    return int("".join(str(int(c, 36)) for c in iban[4:] + iban[:4])) % 97 == 1


def _iban_in(text: str) -> str | None:
    """Return the first IBAN in the text, with or without spaces.

    A candidate grows one word at a time and counts once its check digits are right.
    So a word after the IBAN never joins it.
    """
    for start in _IBAN_START.finditer(text):
        compact = ""
        for word in re.findall(r"[A-Za-z0-9]+", text[start.start():]):
            compact += word
            if len(compact) > _IBAN_LENGTHS[-1]:
                break
            if len(compact) in _IBAN_LENGTHS and _checksum_ok(compact):
                return compact
    return None


def parse(path: Path) -> ParseResult:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        text = fh.read()
    delimiter = _header_delimiter(text)
    if delimiter is None:
        raise ValueError(f"no DKB header line in the first {SCAN_LINES} lines of {path.name}")

    rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    above = list(takewhile(lambda row: row != HEADER, rows))  # A list, so rows now stands after the header.
    iban = next((found for row in above for cell in row if (found := _iban_in(cell))), None)
    tx_id = numbered_ids()

    def transaction(row: list[str]) -> Transaction | str:
        if len(row) != len(HEADER):
            return "malformed"
        cells = dict(zip(HEADER, (c.strip() for c in row)))
        status, kind = cells["Status"], cells["Umsatztyp"]
        if status and status != "Gebucht":
            return f"state={status}"
        if not status or kind not in ("Eingang", "Ausgang"):
            return "malformed"
        amount, credit = _amount(cells["Betrag (€)"]), kind == "Eingang"
        if amount and (amount > 0) != credit:  # The type and the sign disagree.
            return "malformed"
        return Transaction(
            source="dkb",
            account=f"DKB {iban[-4:]}" if iban else "DKB",
            booked_date=_day(cells["Buchungsdatum"]),
            amount_eur=amount,
            currency="EUR",
            raw_amount=cells["Betrag (€)"],
            payee_raw=cells["Zahlungspflichtige*r" if credit else "Zahlungsempfänger*in"],
            tx_id=tx_id("dkb", iban or "", *row),
            memo=cells["Verwendungszweck"],
            booking_type=kind,
            mandate_ref=cells["Mandatsreferenz"] or None,
            creditor_id=cells["Gläubiger-ID"] or None,
            account_iban=iban,
            counterparty_iban=cells["IBAN"].replace(" ", "") or None,
        )

    return collect(filled(rows), transaction)
