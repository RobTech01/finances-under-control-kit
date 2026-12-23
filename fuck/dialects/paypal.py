"""PayPal dialect: the activity CSV with English column names.

The numbers use the German locale.
_decimal checks that shape first, so English numbers are skipped and never read 100x wrong.
Dates are day-first.
A US-ordered file would swap day and month unseen, but its numbers fail the shape check.

The file is a full ledger: purchases, funding legs, currency conversions and holds.
The status filter drops the holds, and normalize.py sorts the rest by `Type`.
`Net` is the signed cash impact, with the fee already in it.
A `Reference Txn ID` that starts with `B-` is a billing agreement, which PayPal uses as its mandate.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fuck.dialects._rows import first_line, flags, parse_dicts
from fuck.model import Format, ParseResult, Transaction, derive_tx_id

INFO = Format("PayPal CSV", checked=True)

_SNIFF_PREFIX = '"Date","Time","TimeZone","Name"'

# "Type" is a label. A row without it is still real money.
_REQUIRED = ("Date", "Net", "Currency", "Transaction ID", "Status")

# Dots between groups of three digits, then a decimal comma: "-1.234,56".
_AMOUNT_SHAPE = re.compile(r"-?\d{1,3}(\.\d{3})*(,\d+)?")


def sniffs(sample: bytes) -> bool:
    return first_line(sample).startswith(_SNIFF_PREFIX)


def _decimal(text: str) -> Decimal:
    if not _AMOUNT_SHAPE.fullmatch(text):
        raise InvalidOperation(f"not a German-locale decimal amount: {text!r}")
    return Decimal(text.replace(".", "").replace(",", "."))


def _transaction(row: dict) -> Transaction | str:
    if any(not row.get(field) for field in _REQUIRED):
        return "malformed"
    if row["Status"] != "Completed":  # Before the cells: a Pending row with a bad date is still Pending.
        return f"state={row['Status']}"

    currency = row["Currency"]
    net, fee = _decimal(row["Net"]), _decimal(row.get("Fee") or "0")
    notes = (row.get(field) for field in ("Item Title", "Subject", "Note"))
    reference = row.get("Reference Txn ID") or ""
    return Transaction(
        source="paypal",
        account=f"PayPal {currency}",
        booked_date=datetime.strptime(row["Date"], "%d/%m/%Y").date(),
        amount_eur=net if currency == "EUR" else None,
        currency=currency,
        raw_amount=row.get("Gross") or row["Net"],
        payee_raw=row.get("Name") or "",
        tx_id=derive_tx_id("paypal", row["Transaction ID"]),
        memo=" / ".join(dict.fromkeys(filter(None, notes))),
        booking_type=row.get("Type") or "",
        mandate_ref=reference if reference.startswith("B-") else None,
        quality=flags(non_eur_unconverted=currency != "EUR", fee_deducted=fee != 0),
    )


def parse(path: Path) -> ParseResult:
    return parse_dicts(path, _transaction)
