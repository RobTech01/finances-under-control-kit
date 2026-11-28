"""N26 CSV dialect, in three known layouts.

The layouts come from one public importer.
No real file was read, so the format stays unchecked.
The file is UTF-8 with a comma delimiter and quoted fields.
Dates are ISO dates.
Amounts use a decimal point, and a minus sign marks a debit.
A decimal comma is not accepted, so the row becomes a skipped row.
Its reason is "malformed".

LAYOUTS is one table.
It maps each field of the parser to a column name of each layout.
The header must match one layout in every field name, with the same case.
The category column may be absent.

The file holds no number of its own account.
So account_iban stays empty.
The other side of a row may hold an IBAN.
Then the generic rules can find a transfer to an exported account.
The file has no row id.
So a hash of the stable fields plus a repeat counter makes the tx_id.
The category and the type text stay out, because they change between exports.
The counter keeps two identical rows of one file apart.

Known limit: two layouts name no account.
Two N26 accounts then share one label, and identical rows collapse.
So the Logs page tells the user to give the files of one N26 account only.
Known limit, unconfirmed on a real file: in the English v2 layout,
a move between the main account and a Space may show as two rows.
Both rows then count as income and spending.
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

INFO = Format("N26 CSV", checked=False)

_OPTIONAL = ("Kategorie", "Category")
# Layout name: its columns in file order, then the column of each parser field.
# "account" is the account name, and only one layout has it.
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

_ID_FIELDS = ("payee", "iban", "memo", "amount", "foreign_amount", "foreign_currency")
_NO_ACCOUNT_NAME = ("This file does not name its account. Use the files of one N26",
                    "account only in one run.")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_AMOUNT = re.compile(r"-?\d+(\.\d+)?")
_IBAN = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}")


def _layout(header: list[str]) -> dict[str, str] | None:
    """Return the field map of the layout that the header matches, else None."""
    header = [name.strip() for name in header]
    for columns, fields in LAYOUTS.values():
        if header == list(columns) or header == [c for c in columns if c not in _OPTIONAL]:
            return fields
    return None


def _first_row(text: str) -> list[str]:
    return next(csv.reader(io.StringIO(text, newline="")), [])


def sniffs(sample: bytes) -> bool:
    # utf-8-sig strips a leading UTF-8 BOM if present.
    return _layout(_first_row(sample.decode("utf-8-sig", errors="replace"))) is not None


def parse(path: Path) -> ParseResult:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        header = [name.strip() for name in next(rows, [])]
        fields = _layout(header)
        if fields is None:
            raise ValueError(f"no N26 header line in {path.name}")

        transactions: list[Transaction] = []
        skipped: list[SkippedRow] = []
        # Counts repeats of one row within this file only.
        repeats: Counter[tuple[str, ...]] = Counter()

        for row in rows:
            if not any(cell.strip() for cell in row):
                continue  # An empty line or a line of blank cells.
            cells = dict(zip(header, (c.strip() for c in row)))
            amount_cell, day_cell = cells.get(fields["amount"], ""), cells.get(fields["date"], "")
            if len(row) != len(header) or not _AMOUNT.fullmatch(amount_cell) or not _DATE.fullmatch(day_cell):
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue
            try:
                booked_date = date.fromisoformat(day_cell)
            except ValueError:
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            name = cells.get(fields.get("account", ""), "")
            account = f"N26 {name}" if name else "N26"
            # No row id exists.
            # So the id hashes the stable fields, with a counter for repeats.
            # The category and the type text vary between exports, so they stay out.
            key = ("n26", account, day_cell, *(cells[fields[f]] for f in _ID_FIELDS))
            tx_id = derive_tx_id(*key, str(repeats[key]))
            repeats[key] += 1

            iban = cells[fields["iban"]].replace(" ", "").upper()
            transactions.append(
                Transaction(
                    source="n26",
                    account=account,
                    booked_date=booked_date,
                    amount_eur=Decimal(amount_cell),
                    currency="EUR",
                    raw_amount=amount_cell,
                    payee_raw=cells[fields["payee"]],
                    tx_id=tx_id,
                    memo=cells[fields["memo"]],
                    booking_type=cells[fields["kind"]],
                    counterparty_iban=iban if _IBAN.fullmatch(iban) else None,
                )
            )

    notes = () if "account" in fields else _NO_ACCOUNT_NAME
    return ParseResult(transactions=transactions, skipped=tuple(skipped), notes=notes)
