"""N26 CSV dialect, in three layouts taken from one public importer.

Amounts have a decimal point and dates are ISO dates.
The header must match one layout exactly, but the category column may be absent.

Known limit: two layouts name no account.
Two N26 accounts then share one label, and identical rows collapse.
Known limit: a renamed account reads as a second one, so files that overlap count twice.
Known limit, not seen on a real file: in the English v2 layout,
a move between the main account and a Space may show as two rows.
Both rows then count as income and spending.
"""

from __future__ import annotations

import csv
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from fuck.dialects._rows import collect, filled, first_line, numbered_ids
from fuck.model import Format, ParseResult, Transaction

INFO = Format("N26 CSV", checked=False)

_OPTIONAL = ("Kategorie", "Category")
# Each layout: its columns in file order, then the column of each parser field.
LAYOUTS = {
    "german": (
        ("Datum", "Empfänger", "Kontonummer", "Transaktionstyp", "Verwendungszweck", "Kategorie",
         "Betrag (EUR)", "Betrag (Fremdwährung)", "Fremdwährung", "Wechselkurs"),
        dict(foreign_amount="Betrag (Fremdwährung)", foreign_currency="Fremdwährung",
             date="Datum", payee="Empfänger", iban="Kontonummer", kind="Transaktionstyp",
             memo="Verwendungszweck", amount="Betrag (EUR)"),
    ),
    "english-1": (
        ("Date", "Payee", "Account number", "Transaction type", "Payment reference", "Category",
         "Amount (EUR)", "Amount (Foreign Currency)", "Type Foreign Currency", "Exchange Rate"),
        dict(foreign_amount="Amount (Foreign Currency)", foreign_currency="Type Foreign Currency",
             date="Date", payee="Payee", iban="Account number", kind="Transaction type",
             memo="Payment reference", amount="Amount (EUR)"),
    ),
    "english-2": (
        ("Booking Date", "Value Date", "Partner Name", "Partner Iban", "Type", "Payment Reference",
         "Account Name", "Amount (EUR)", "Original Amount", "Original Currency", "Exchange Rate"),
        dict(foreign_amount="Original Amount", foreign_currency="Original Currency",
             date="Booking Date", payee="Partner Name", iban="Partner Iban", kind="Type",
             memo="Payment Reference", amount="Amount (EUR)", account="Account Name"),
    ),
}

# The category and the type text change between exports, so they stay out of the id.
_ID_FIELDS = ("payee", "iban", "memo", "amount", "foreign_amount", "foreign_currency")
_NO_ACCOUNT_NAME = ("This file does not name its account. Use the files of one N26",
                    "account only in one run.")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_AMOUNT = re.compile(r"-?\d+(\.\d+)?")
_IBAN = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}")


def _layout(header: list[str]) -> dict[str, str] | None:
    """Return the field map of the layout that the header matches, else None."""
    for columns, fields in LAYOUTS.values():
        if header == list(columns) or header == [c for c in columns if c not in _OPTIONAL]:
            return fields
    return None


def _header(rows) -> list[str]:
    return [name.strip() for name in next(rows, [])]


def sniffs(sample: bytes) -> bool:
    return _layout(_header(csv.reader([first_line(sample)]))) is not None


def parse(path: Path) -> ParseResult:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        header = _header(rows)
        fields = _layout(header)
        if fields is None:
            raise ValueError(f"no N26 header line in {path.name}")
        tx_id = numbered_ids()

        def transaction(row: list[str]) -> Transaction | str:
            if len(row) != len(header):
                return "malformed"
            by_name = dict(zip(header, (c.strip() for c in row)))
            cell = {field: by_name[column] for field, column in fields.items()}
            if not _AMOUNT.fullmatch(cell["amount"]) or not _DATE.fullmatch(cell["date"]):
                return "malformed"
            booked = date.fromisoformat(cell["date"])
            account = " ".join(filter(None, ("N26", cell.get("account"))))
            iban = cell["iban"].replace(" ", "").upper()
            return Transaction(
                source="n26",
                account=account,
                booked_date=booked,
                amount_eur=Decimal(cell["amount"]),
                currency="EUR",
                raw_amount=cell["amount"],
                payee_raw=cell["payee"],
                tx_id=tx_id("n26", account, cell["date"], *(cell[f] for f in _ID_FIELDS)),
                memo=cell["memo"],
                booking_type=cell["kind"],
                counterparty_iban=iban if _IBAN.fullmatch(iban) else None,
            )

        result = collect(filled(rows), transaction)
    return result if "account" in fields else replace(result, notes=_NO_ACCOUNT_NAME)
