"""Trade Republic dialect: the native Transaktionsexport CSV.

The file is plain UTF-8 comma CSV with every field quoted.
`amount` is already signed.
For FX rows, TR has already converted it to EUR.
`original_amount`, `original_currency` and `fx_rate` describe that
conversion.
The parser does not perform it.

The signed `fee` and `tax` columns are separate.
They fold into `amount_eur`.
TR withholds KESt at source.
So the cash impact of a taxed row differs from the gross `amount`.
`tax_deducted` flags that, in the same way as `fee_deducted`.
`fee` is negative on buys.
The sign of `tax` is inferred, not observed.
Check it against the first taxed dividend or sale, then drop this caveat.

There is no state column, because everything that TR exports is already booked.
So this dialect has exactly one skip reason, "malformed".
It never raises an error per row.

`tx_id` hashes `transaction_id` alone.
This is the rank-1 discriminator of model.py.
It is a source-native immutable UUID, present on every row.
The hash deliberately leaves out the `account` label.
`account` is a display string built from `account_type`.
That is a cosmetic field and has no bearing on which transaction this is.
TR may rename it.
Mixing it into the hash would then re-hash every row and break
re-export dedup.
That is the exact failure that the model.py docstring warns about for
the balance-based fallback of Revolut.
The UUID alone is already stable across re-exports and globally unique,
so nothing else is needed.
"""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fuck.model import Format, ParseResult, SkippedRow, Transaction, derive_tx_id

_SNIFF_PREFIX = '"datetime","date","account_type"'

# These fields hold the rank-1 discriminators (see model.py), minus "type".
# The guard rationale is the same as the one that revolut.py documents for "Balance".
# A row without a non-transactional column is still real money.
# The parser must count it (booking_type="").
# It must not skip the row as malformed over a cosmetic field.
# account_type is likewise deliberately NOT required here.
# It only feeds the account label and is not transactional data.
_REQUIRED_FIELDS = ("date", "amount", "currency", "transaction_id")


INFO = Format("Trade Republic CSV", checked=True)


def sniffs(sample: bytes) -> bool:
    # utf-8-sig strips a leading UTF-8 BOM if present.
    # It reads BOM-less files the same way.
    # So exports saved with a BOM still sniff correctly.
    text = sample.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0] if text else ""
    return first_line.startswith(_SNIFF_PREFIX)


def parse(path: Path) -> ParseResult:
    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []

    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if any(not row.get(field) for field in _REQUIRED_FIELDS):
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            try:
                booked_date = date.fromisoformat(row["date"])
                amount = Decimal(row["amount"])
                fee = Decimal(row["fee"]) if row.get("fee") else Decimal("0")
                tax = Decimal(row["tax"]) if row.get("tax") else Decimal("0")
            except (InvalidOperation, ValueError):
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            if not (amount.is_finite() and fee.is_finite() and tax.is_finite()):
                # Decimal("NaN") and Decimal("Infinity") parse without
                # raising InvalidOperation.
                # They would poison sum(amount_eur) and every KPI built on it.
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            currency = row["currency"]
            quality: list[str] = []
            if currency == "EUR":
                amount_eur = amount + fee + tax
            else:
                amount_eur = None
                quality.append("non_eur_unconverted")

            if fee != 0:
                quality.append("fee_deducted")
            if tax != 0:
                quality.append("tax_deducted")

            payee_raw = row.get("counterparty_name") or row.get("name") or ""
            # The restval of DictReader is None, not "".
            # So `or ""` is required, to keep a literal "None" out of the label.
            # Use join instead of an f-string.
            # Then an empty or missing account_type gives "TR", never the
            # trailing-space "TR ".
            account = " ".join(t for t in ("TR", row.get("account_type") or "") if t)
            tx_id = derive_tx_id("tr", row["transaction_id"])

            transactions.append(
                Transaction(
                    source="tr",
                    account=account,
                    booked_date=booked_date,
                    amount_eur=amount_eur,
                    currency=currency,
                    raw_amount=row["amount"],
                    payee_raw=payee_raw,
                    tx_id=tx_id,
                    memo=row.get("description") or "",
                    booking_type=row.get("type") or "",
                    mcc=row.get("mcc_code") or None,
                    quality=tuple(quality),
                    counterparty_iban=row.get("counterparty_iban") or None,
                )
            )

    return ParseResult(transactions=transactions, skipped=tuple(skipped))
