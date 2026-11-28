r"""PayPal dialect: the CSV export of the consumer activity.

The headers are English-locale:
`Date, Time, TimeZone, Name, Type, Status, Currency, Gross, Fee, Net, ...,
Transaction ID, ..., Reference Txn ID, ..., Balance Impact`.
The numbers use the German locale, with a decimal comma.

`_decimal` enforces this number shape and does not assume it.
The amount text, minus an optional leading `-`, must match
`\d{1,3}(\.\d{3})*(,\d+)?` (dot-thousands, comma-decimal) before any
conversion.
The parser rejects anything else and skips the row as `malformed`.
Rejected shapes: English dot-decimal (`32.00`), English comma-thousands
(`1,234.56`), and garbage.
So this dialect fails loudly on its numbers.
A number is never silently 100x or 1000x wrong.
A file with the same header and English-locale numbers trips the shape
guard on its very first amount.

One gap remains, and it concerns dates, not amounts.
The parser reads `Date` as `%d/%m/%Y` (day-first).
A hypothetical US-ordered export would silently swap day and month for
any day value up to 12, because both readings are valid dates.
It would not raise an error.
In practice, other code covers this gap.
A source that reorders its date fields also switches its number locale.
Then the shape guard above fails loudly on the first amount in the file.

The German-locale HEADER variant of the same export has translated
column names and the same data.
It is out of scope here.
Add it only when a real file demands it.
`sniffs` matches the English header only.

The file is the full internal ledger of PayPal.
It holds real merchant and P2P rows plus plumbing.
Plumbing means funding legs like `Bank Deposit to PP Account`,
currency conversions and authorization holds.
Non-Completed rows are plumbing and authorization holds.
So the state filter removes the noisiest rows.
The parser reads the other rows verbatim, including Completed plumbing
such as `General Card Deposit`.
normalize.py classifies them, and `Type` alone identifies them.

`Net` is already the signed cash impact of PayPal.
The parser does NOT fold `Fee` into it a second time.
TR differs here, because it has separate fee and tax columns.
`fee_deducted` only flags that `raw_amount` (`Gross`) differs from the
cash impact.
This is the same net meaning as in the other dialects.
A `Reference Txn ID` that starts with `B-` is a billing-agreement ID.
It is the mandate analog of PayPal.

`tx_id` hashes `Transaction ID` alone.
This is the rank-1 discriminator of model.py, which names PayPal for it
explicitly.
It is a source-native transaction code, present and unique on every row.
`account` stays OUT of the hash on purpose.
It is built from `Currency`, a cosmetic label for each balance.
PayPal may relabel a currency display string.
Mixing `account` into the hash would then re-hash every row and break
re-export dedup.
That is the exact failure that the model.py docstring warns about for
the balance-based fallback of Revolut.
The Transaction ID alone is already stable across re-exports and
globally unique, so nothing else is needed.
The `transaction_id`-only hash of tr.py has the same rationale.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fuck.model import Format, ParseResult, SkippedRow, Transaction, derive_tx_id

_SNIFF_PREFIX = '"Date","Time","TimeZone","Name"'

# These fields hold the rank-1 discriminators (see model.py).
# "Type" is deliberately NOT required.
# The tr and revolut dialects follow the same rule (revolut.py guards "Balance" alike).
# A blank source label is still real money.
# The parser must count it (booking_type="").
# It must not skip the row as malformed over a cosmetic field.
_REQUIRED_FIELDS = ("Date", "Net", "Currency", "Transaction ID", "Status")


INFO = Format("PayPal CSV", checked=True)


def sniffs(sample: bytes) -> bool:
    # utf-8-sig strips a leading UTF-8 BOM if present.
    # It reads BOM-less files the same way.
    # The export of PayPal itself has a BOM, so this matters here more than
    # for the other dialects.
    text = sample.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0] if text else ""
    return first_line.startswith(_SNIFF_PREFIX)


# German-locale amount shape: an optional leading "-", then 1-3 digits,
# then any number of ".XXX" thousands groups, then an optional ",XXX..."
# decimal part.
# Every money cell in the export matches this shape.
# English dot-decimal ("32.00") and English comma-thousands ("1,234.56") do not.
_AMOUNT_SHAPE = re.compile(r"-?\d{1,3}(\.\d{3})*(,\d+)?")


def _decimal(text: str) -> Decimal:
    # Shape guard BEFORE conversion.
    # Reject anything that is not dot-thousands and comma-decimal.
    # A file with the same header and English-locale numbers then fails
    # loudly here.
    # English-locale numbers are dot-decimal, or comma-thousands with dot-decimal.
    # Without the guard, they would silently parse 100x or 1000x wrong.
    # Only then strip the thousands dot (if any) and turn the decimal
    # comma into a decimal point: "-1.234,56" becomes "-1234.56".
    if not _AMOUNT_SHAPE.fullmatch(text):
        raise InvalidOperation(f"not a German-locale decimal amount: {text!r}")
    return Decimal(text.replace(".", "").replace(",", "."))


def parse(path: Path) -> ParseResult:
    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []

    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if any(not row.get(field) for field in _REQUIRED_FIELDS):
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            # The skip order is fixed: presence of required fields, then
            # state, then the per-cell parse guards below.
            # The parser skips a non-Completed row for its state before it
            # judges the cell shapes.
            # State is the broader truth about the row.
            # Example: a Pending row with a garbage date still reports
            # "state=Pending", never "malformed".
            status = row["Status"]
            if status != "Completed":
                skipped.append(SkippedRow(reason=f"state={status}", raw=repr(row)))
                continue

            try:
                booked_date = datetime.strptime(row["Date"], "%d/%m/%Y").date()
                net = _decimal(row["Net"])
                fee_raw = row.get("Fee")
                fee = _decimal(fee_raw) if fee_raw else Decimal("0")
            except (InvalidOperation, ValueError):
                skipped.append(SkippedRow(reason="malformed", raw=repr(row)))
                continue

            currency = row["Currency"]
            quality: list[str] = []
            if currency == "EUR":
                amount_eur = net
            else:
                amount_eur = None
                quality.append("non_eur_unconverted")

            if fee != 0:
                quality.append("fee_deducted")

            # Item Title, Subject, Note, Reference Txn ID, Name and Type
            # are all non-required.
            # DictReader gives the missing trailing columns of a short row
            # restval=None (not "").
            # A narrower column set omits the key entirely.
            # row.get(...) or "" survives both without ever raising per row.
            memo = " / ".join(
                dict.fromkeys(
                    t
                    for t in (
                        row.get("Item Title") or "",
                        row.get("Subject") or "",
                        row.get("Note") or "",
                    )
                    if t
                )
            )

            reference_txn_id = row.get("Reference Txn ID") or ""
            mandate_ref = (
                reference_txn_id if reference_txn_id.startswith("B-") else None
            )

            payee_raw = row.get("Name") or ""
            account = f"PayPal {currency}"
            tx_id = derive_tx_id("paypal", row["Transaction ID"])

            # Gross and Net are both verbatim source cells for the same money.
            # Net is required, so it is always present.
            # It is the fallback original when Gross is empty or missing.
            raw_amount = row.get("Gross") or row["Net"]

            transactions.append(
                Transaction(
                    source="paypal",
                    account=account,
                    booked_date=booked_date,
                    amount_eur=amount_eur,
                    currency=currency,
                    raw_amount=raw_amount,
                    payee_raw=payee_raw,
                    tx_id=tx_id,
                    memo=memo,
                    booking_type=row.get("Type") or "",
                    mandate_ref=mandate_ref,
                    creditor_id=None,
                    mcc=None,
                    quality=tuple(quality),
                )
            )

    return ParseResult(transactions=transactions, skipped=tuple(skipped))
