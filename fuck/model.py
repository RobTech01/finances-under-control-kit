"""The canonical Transaction contract.

The contract is frozen, including the two IBAN fields.
Dialects and tests rely on the field names and their order.
Change them only on purpose.
Dialect parsers (fuck/dialects/) produce these rows.
normalize.py fills payee_norm later.
This module holds data and one hash helper, which dialects use to derive
stable, order-sensitive IDs.
Nothing else belongs here.

Controlled vocabulary (part of the frozen contract).
Add a new value to this list first, before it appears in any dialect.

- ``Transaction.quality`` flags: ``"non_eur_unconverted"``,
  ``"fee_deducted"``, ``"tax_deducted"`` (TR: withheld KESt makes the cash
  impact differ from the gross amount).
- ``SkippedRow.reason`` shapes: ``"state=<STATE>"`` (``STATE`` is the raw
  status value the source used, e.g. ``"state=PENDING"``), ``"malformed"``,
  ``"unsupported=multi-txdtls"`` (camt: a single ``Ntry`` holds more
  than one ``TxDtls``).
"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Format:
    """What a dialect module says about itself (its INFO line).

    ``checked`` is True only after the parser has read a real file of
    that source.
    The report flags every file of an unchecked format.

    ``hint`` is a word that the rows of other accounts show as payee
    when money goes to this source. With such rows and no file of this
    format, the report names the missing export. Leave it empty when
    the word is no proof (a transfer that shows the holder's own name).
    """
    label: str
    checked: bool
    hint: str = ""


@dataclass(frozen=True, slots=True)
class Transaction:
    source: str                      # Dialect name, e.g. "revolut".
    account: str                     # Pocket or account identity, e.g. "Revolut Current EUR".
    booked_date: datetime.date
    amount_eur: Decimal | None       # Signed. None means not computable in EUR (the quality flag says why).
    currency: str                    # ISO code of the native currency of the row.
    raw_amount: str                  # Original amount cell, verbatim.
    payee_raw: str
    tx_id: str                       # Result of derive_tx_id(...).
    payee_norm: str = ""             # normalize.py fills it later. "" until then.
    memo: str = ""
    booking_type: str = ""           # Own label of the source (DAUERAUFTRAG, CARD_PAYMENT, ...).
    mandate_ref: str | None = None
    creditor_id: str | None = None
    mcc: str | None = None
    quality: tuple[str, ...] = ()    # E.g. ("non_eur_unconverted", "fee_deducted").
    account_iban: str | None = None       # IBAN of the account that holds this row (camt, DKB).
    counterparty_iban: str | None = None  # IBAN of the other side (camt, DKB, TR).


@dataclass(frozen=True, slots=True)
class SkippedRow:
    reason: str                      # "state=PENDING", "state=REVERTED", "malformed", "unsupported=multi-txdtls".
    raw: str                         # Raw CSV line, XML element string, or repr of the row dict.


@dataclass(frozen=True, slots=True)
class ParseResult:
    transactions: list[Transaction]
    skipped: tuple[SkippedRow, ...] = ()
    checked: bool | None = None      # None means: use INFO.checked of the format.
    notes: tuple[str, ...] = ()      # Logs lines that the parser adds for this file.


def derive_tx_id(*parts: str) -> str:
    """Return the first 16 hex chars of the sha256 of "|".join(parts).

    The result depends on the order of the parts.
    Dialects choose parts that stay stable across re-exports of the same
    row, so overlapping exports dedup.
    The parts must differ between genuinely different rows.
    Pick the per-row discriminator in this order.
    Prefer (1). Use (2) only when the source leaves no choice.

    1. A source-native immutable transaction code (e.g. PayPal's
       Transaktionscode), whenever the source provides one.
       PayPal MUST use it.
    2. A running balance, only as a last resort for sources with no row
       ID of their own (Revolut today).
       This is unstable: a balance is DERIVED state, not an identity.
       An earlier PENDING row may post later.
       Then the balance of every later row shifts.
       Re-exporting the same real transaction after that point gives a
       different tx_id.
       Then overlapping exports fail to dedup.
    """
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return digest[:16]
