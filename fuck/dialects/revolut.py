"""Revolut CSV dialect. Each export file covers one currency pocket."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fuck.dialects._rows import first_line, flags, money, parse_dicts
from fuck.model import Format, ParseResult, Transaction, derive_tx_id

INFO = Format("Revolut CSV", checked=False, hint="Revolut")  # Card top-ups show the name.

HEADER = "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance"

# "Balance" is not required. It only feeds the id, and a row without it is still real money.
_REQUIRED = ("Type", "Product", "Completed Date", "Description", "Amount", "Fee", "Currency")


def sniffs(sample: bytes) -> bool:
    return first_line(sample).strip() == HEADER


def _transaction(row: dict) -> Transaction | str:
    state = row.get("State")
    if state is None:  # A truncated row has no state to name.
        return "malformed"
    if state != "COMPLETED":
        return f"state={state}"
    if any(not row.get(field) for field in _REQUIRED):
        return "malformed"

    currency, completed = row["Currency"], row["Completed Date"]
    account = f"Revolut {row['Product']} {currency}"
    fee = money(row["Fee"])
    amount = money(row["Amount"]) - fee
    return Transaction(
        source="revolut",
        account=account,
        booked_date=date.fromisoformat(completed[:10]),
        amount_eur=amount if currency == "EUR" else None,
        currency=currency,
        raw_amount=row["Amount"],
        payee_raw=row["Description"],
        tx_id=derive_tx_id("revolut", account, completed, row["Amount"], row["Fee"], currency,
                           row["Description"], row.get("Balance") or ""),
        booking_type=row["Type"],
        quality=flags(fee_deducted=fee != 0, non_eur_unconverted=currency != "EUR"),
    )


def parse(path: Path) -> ParseResult:
    return parse_dicts(path, _transaction)
