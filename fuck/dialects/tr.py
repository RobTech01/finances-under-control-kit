"""Trade Republic dialect: the native Transaktionsexport CSV.

`amount` is signed, and Trade Republic has already converted FX rows to EUR.
`fee` and `tax` are signed columns of their own and fold into `amount_eur`,
because Trade Republic withholds KESt at source.
The sign of `tax` is inferred, not observed.
Check it on the first taxed dividend or sale, then drop this caveat.
The file has no state column, because it holds booked rows only.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fuck.dialects._rows import first_line, flags, money, parse_dicts
from fuck.model import Format, ParseResult, Transaction, derive_tx_id

INFO = Format("Trade Republic CSV", checked=True)

_SNIFF_PREFIX = '"datetime","date","account_type"'

# "type" and "account_type" are labels. A row without them is still real money.
_REQUIRED = ("date", "amount", "currency", "transaction_id")


def sniffs(sample: bytes) -> bool:
    return first_line(sample).startswith(_SNIFF_PREFIX)


def _transaction(row: dict) -> Transaction | str:
    if any(not row.get(field) for field in _REQUIRED):
        return "malformed"

    currency = row["currency"]
    fee, tax = money(row.get("fee") or "0"), money(row.get("tax") or "0")
    amount = money(row["amount"]) + fee + tax
    return Transaction(
        source="tr",
        account=" ".join(filter(None, ("TR", row.get("account_type")))),
        booked_date=date.fromisoformat(row["date"]),
        amount_eur=amount if currency == "EUR" else None,
        currency=currency,
        raw_amount=row["amount"],
        payee_raw=row.get("counterparty_name") or row.get("name") or "",
        tx_id=derive_tx_id("tr", row["transaction_id"]),
        memo=row.get("description") or "",
        booking_type=row.get("type") or "",
        mcc=row.get("mcc_code") or None,
        quality=flags(non_eur_unconverted=currency != "EUR", fee_deducted=fee != 0, tax_deducted=tax != 0),
        counterparty_iban=row.get("counterparty_iban") or None,
    )


def parse(path: Path) -> ParseResult:
    return parse_dicts(path, _transaction)
