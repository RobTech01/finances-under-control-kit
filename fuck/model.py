"""The canonical Transaction contract. Dialects produce these rows.

Dialects and tests rely on the field names and their order, so change them only on purpose.
Add a new flag or reason to this list before a dialect uses it.

- ``Transaction.quality``: ``"non_eur_unconverted"``, ``"fee_deducted"``, ``"tax_deducted"``.
- ``SkippedRow.reason``: ``"state=<STATE>"`` with the raw status of the source,
  ``"malformed"``, ``"unsupported=multi-txdtls"`` (one camt entry with several details).
"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Format:
    """What a dialect says about itself (its INFO line)."""
    label: str
    checked: bool                    # True once the parser has read a real file. Logs flags the others.
    # The payee word that other accounts show when money goes to this source.
    # It lets the report name a missing export. Leave it empty when the word is no proof.
    hint: str = ""


@dataclass(frozen=True, slots=True)
class Transaction:
    source: str                      # Dialect name, e.g. "revolut".
    account: str                     # Pocket or account identity, e.g. "Revolut Current EUR".
    booked_date: datetime.date
    amount_eur: Decimal | None       # Signed. None when the row is not in EUR.
    currency: str                    # ISO code of the row.
    raw_amount: str                  # Original amount cell, verbatim.
    payee_raw: str
    tx_id: str                       # Result of derive_tx_id(...).
    payee_norm: str = ""             # normalize.py fills it.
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
    reason: str                      # See the module docstring.
    raw: str                         # Raw CSV line, XML element string, or repr of the row dict.


@dataclass(frozen=True, slots=True)
class ParseResult:
    transactions: list[Transaction]
    skipped: tuple[SkippedRow, ...] = ()
    checked: bool | None = None      # None means: use INFO.checked of the format.
    notes: tuple[str, ...] = ()      # Logs lines that the parser adds for this file.
    dialect: str = ""                # Registry key. parse_file fills it.


def derive_tx_id(*parts: str) -> str:
    """Hash the parts, in order, to 16 hex characters.

    Overlapping exports dedup on this id, so the parts must stay the same in every export.
    Use the transaction code of the source alone when it is known to be unique.
    A display label in the hash breaks dedup when the source renames it.
    A running balance (Revolut) is the last resort.
    It shifts when an earlier pending row posts, and dedup then fails.
    """
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
