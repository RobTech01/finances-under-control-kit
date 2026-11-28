"""Fixed-cost detection: which payments recur.

Rows group by sign and by mandate_ref when present, else by payee_norm.
One SEPA mandate is one contract, even when the payee text varies.

A group recurs in one of two cases.
Case 1: the booking_type of a row names a standing order.
Case 2: the group has MONTHLY_MIN_HITS or more rows, and the median gap
between their booked dates lies in MONTHLY_GAP_DAYS.
A mandate alone is no signal.
Aggregators (PayPal, Klarna, Amazon Pay) collect one-off purchases
under one mandate.
Quarterly and yearly cadence are a stated limitation.

The price of a running monthly-cadence group is the median of its last
three hits.
This applies to a group with three or more hits, or two equal ones.
The page says what a contract costs now, so a raise is not averaged away.
One odd hit (a bonus, an FX swing on a USD subscription, a one-off
charge) cannot set the price.
An ended group keeps the same price, so the page shows what it cost
when it stopped.
Every group without a monthly cadence divides the window sum by the
covered months of the group's own account.
So a short export inside a longer run is not spread thin.

`was` reads only prices paid twice or more in a row.
When the current price is the latest of them, `was` is the one before it.
So an FX swing or a one-off never reads as a price change.
A raise stays visible while its old price is in the window.
After two raises, `was` is the price just before the current one.

A group has ended when its last hit lies too long before the last
booked date of the account of that hit.
So a shorter export, or a move to another account, does not end a contract.
For a monthly group, "too long" means more than MONTHLY_GAP_DAYS[1] days.
For a standing order, it means more than the median gap between its own
distinct order dates plus STANDING_ORDER_GRACE_DAYS.
Quarterly orders run too.
A standing order with one order date has no gap to judge and never ends.
`ended` carries the date of the last hit.
audit.py keeps ended groups out of ratio and margin and lists them.
So dropping them is never silent.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import groupby
from statistics import median

from fuck.model import Transaction

MONTHLY_MIN_HITS = 3
MONTHLY_GAP_DAYS = (28, 35)        # Inclusive. Applies to the median gap between consecutive booked dates.
STANDING_ORDER = "dauerauftrag"    # Casefolded substring of booking_type.
MIN_MONTHS = 3                     # A shorter page says interval detection lacks data.
STANDING_ORDER_GRACE_DAYS = 7      # Added to the median gap of a standing order.


@dataclass(frozen=True)
class Recurring:
    payee: str                     # payee_norm of the last row of the group.
    signal: str                    # "standing order" or "monthly".
    sum_eur: Decimal               # Signed sum of the rows of the group in the window.
    monthly_eur: Decimal           # Current price (last price once ended), else sum_eur divided by covered months.
    annual_eur: Decimal            # monthly_eur times 12.
    was_eur: Decimal | None = None # The price before the current one, when it changed.
    key: str = ""                  # group_key() of its rows.
    ended: date | None = None      # Date of the last hit when the group has stopped.


def _monthly_cadence(rows: list[Transaction]) -> bool:
    days = sorted(tx.booked_date for tx in rows)
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    low, high = MONTHLY_GAP_DAYS
    return bool(gaps) and low <= median(gaps) <= high


def _ended(signal: str, rows: list[Transaction], end: date) -> bool:
    """Say if a group has ended. rows are sorted by date.

    end is the last booked date of the account of the last hit.
    """
    if signal == "monthly":
        return (end - rows[-1].booked_date).days > MONTHLY_GAP_DAYS[1]
    # Only the distinct dates of the order set its cadence.
    # Two orders on one day, or ad hoc transfers to the same payee, must not shrink the gap.
    days = sorted({tx.booked_date for tx in rows if STANDING_ORDER in tx.booking_type.casefold()})
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    return bool(gaps) and (end - days[-1]).days > median(gaps) + STANDING_ORDER_GRACE_DAYS


def _signal(rows: list[Transaction]) -> str | None:
    if any(STANDING_ORDER in tx.booking_type.casefold() for tx in rows):
        return "standing order"
    if len(rows) >= MONTHLY_MIN_HITS and _monthly_cadence(rows):
        return "monthly"
    return None


def group_key(tx: Transaction) -> str:
    return tx.mandate_ref or tx.payee_norm


def recurring(pool: Iterable[Transaction], months: Mapping[str, Decimal],
              ends: Mapping[str, date] | None = None) -> list[Recurring]:
    """Return recurring groups of EUR rows, largest annual amount first (ties: by payee).

    months maps each account to its covered months.
    A group that spans several accounts divides by the longest,
    and never by less than 1.
    ends maps each account to its last booked date.
    By default it is the last date of the pool for each account.
    """
    pool = list(pool)
    if ends is None:
        ends = {}
        for tx in pool:
            ends[tx.account] = max(ends.get(tx.account, tx.booked_date), tx.booked_date)
    groups: dict[tuple[str, bool], list[Transaction]] = defaultdict(list)
    for tx in pool:
        groups[(group_key(tx), tx.amount_eur > 0)].append(tx)
    found = []
    for (key, _), rows in groups.items():
        signal = _signal(rows)
        if signal:
            total = sum(tx.amount_eur for tx in rows)
            span = max(Decimal(1), *(months[tx.account] for tx in rows))
            rows.sort(key=lambda tx: tx.booked_date)
            amounts = [tx.amount_eur for tx in rows]
            monthly, was = total / span, None
            last = rows[-1].booked_date
            ended = _ended(signal, rows, max(ends[tx.account] for tx in rows if tx.booked_date == last))
            tail = amounts[-3:]
            if _monthly_cadence(rows) and (len(tail) == 3 or tail == tail[:1] * 2):
                monthly = median(tail)
                repeated = [a for a, g in groupby(amounts) if len(list(g)) >= 2]
                if len(repeated) >= 2 and repeated[-1] == monthly != repeated[-2]:
                    was = repeated[-2]
            found.append(Recurring(rows[-1].payee_norm, signal, total, monthly, monthly * 12,
                                   was, key, last if ended else None))
    return sorted(found, key=lambda r: (-abs(r.annual_eur), r.payee))
