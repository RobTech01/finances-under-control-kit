"""Fixed-cost detection: which payments recur, what they cost now, and which have ended.

Rows group by sign, and by mandate, else by payee.
One SEPA mandate is one contract, even when the payee text varies.
A group recurs when a row is a standing order.
It also recurs with MONTHLY_MIN_HITS rows and a median gap in MONTHLY_GAP_DAYS.
An employer also sends refunds and bonuses on other days, so the cadence and price of pay use the payments of the usual size.
A mandate alone is no signal, because PayPal or Klarna collect one-off purchases under one mandate.
Known limit: quarterly and yearly payments show only as standing orders.

Price: the median of the last three hits (or two equal ones) of a monthly group.
So a raise counts in full, and one odd hit (a bonus, an FX swing) does not.
Any other group divides its sum by the covered months of its own account.
`was` compares only prices paid twice or more in a row, so one odd hit is no price change.

End: the last hit lies too long before the last booked date of its account.
So a shorter export, or a move to another account, ends no contract.
A standing order with one date has no gap to judge and never ends.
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
MONTHLY_GAP_DAYS = (28, 35)        # Inclusive, for the median gap between booked dates.
STANDING_ORDER = "dauerauftrag"    # Casefolded substring of booking_type.
MIN_MONTHS = 3                     # A shorter page says interval detection lacks data.
STANDING_ORDER_GRACE_DAYS = 7      # Added to the median gap of a standing order.


@dataclass(frozen=True)
class Recurring:
    payee: str                     # payee_norm of the last row of the group.
    signal: str                    # "standing order" or "monthly".
    sum_eur: Decimal               # Signed sum of the rows of the group in the window.
    monthly_eur: Decimal           # Current price, or the last one once ended.
    annual_eur: Decimal            # monthly_eur times 12.
    was_eur: Decimal | None = None # The price before the current one, when it changed.
    key: str = ""                  # group_key() of its rows.
    ended: date | None = None      # Date of the last hit when the group has stopped.


def _monthly_cadence(rows: list[Transaction]) -> bool:
    days = sorted(tx.booked_date for tx in rows)
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    low, high = MONTHLY_GAP_DAYS
    return bool(gaps) and low <= median(gaps) <= high


def _usual_size(rows: list[Transaction]) -> list[Transaction]:
    """Leave out the extras: payments below half or above twice the usual size, beside one of the usual size.

    The usual size is the median of the largest payment per month, over the 5 months around it.
    A payment with none of the usual size less than a month away is a new pay level.
    When the smaller payments come to more than the rest, they are no extras, and all rows return.
    """
    tops: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for tx in rows:
        month = tx.booked_date.year, tx.booked_date.month
        tops[month] = max(tops[month], tx.amount_eur)
    months = sorted(tops)
    usual = {}
    for i, month in enumerate(months):
        start = max(0, min(i - 2, len(months) - 5))
        usual[month] = median(tops[m] for m in months[start:start + 5])
    sized = [(tx, tx.amount_eur / usual[tx.booked_date.year, tx.booked_date.month]) for tx in rows]
    days = [tx.booked_date for tx, size in sized if Decimal("0.5") <= size <= 2]
    extra = [(tx, size) for tx, size in sized if not Decimal("0.5") <= size <= 2
             and any(abs((tx.booked_date - day).days) < MONTHLY_GAP_DAYS[0] for day in days)]
    left_out = {id(tx) for tx, _ in extra}
    main = [tx for tx in rows if id(tx) not in left_out]
    small = sum(tx.amount_eur for tx, size in extra if size < 1)
    return main if small <= sum(tx.amount_eur for tx in main) else rows


def _ended(signal: str, rows: list[Transaction], end: date) -> bool:
    """rows are sorted by date. end is the last booked date of the account of the last hit."""
    if signal == "monthly":
        return (end - rows[-1].booked_date).days > MONTHLY_GAP_DAYS[1]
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


def merchant(payee: str) -> str:
    """Cut the order reference: "amzn mktp de*ab12" becomes "amzn mktp de".

    PayPal puts the merchant after the star instead.
    """
    head, _, tail = (part.strip() for part in payee.partition("*"))
    if head == "paypal" and tail:
        return tail
    return head or payee


def refund_key(tx: Transaction) -> str:
    """Return what refunds net under: the mandate, else the merchant."""
    return tx.mandate_ref or merchant(tx.payee_norm)


def recurring(pool: Iterable[Transaction], months: Mapping[str, Decimal],
              ends: Mapping[str, date] | None = None) -> list[Recurring]:
    """Return recurring groups of EUR rows, largest annual amount first.

    months maps each account to its covered months.
    A group in several accounts divides by the longest, and never by less than 1.
    ends maps each account to its last booked date, by default the last one in the pool.
    """
    pool = list(pool)
    if ends is None:
        ends = {}
        for tx in pool:
            ends[tx.account] = max(ends.get(tx.account, tx.booked_date), tx.booked_date)
    groups: dict[tuple[str, bool], list[Transaction]] = defaultdict(list)
    for tx in pool:
        groups[(group_key(tx), tx.amount_eur > 0)].append(tx)
    paid: dict[str, Decimal] = defaultdict(Decimal)
    for tx in pool:
        paid[refund_key(tx)] += max(Decimal(0), -tx.amount_eur)
    found = []
    for (key, credit), rows in groups.items():
        rows.sort(key=lambda tx: tx.booked_date)
        signal, hits = _signal(rows), rows
        total = sum(tx.amount_eur for tx in rows)
        # Credits from a payee that is mostly paid are refunds, so nothing helps them to look like pay.
        if credit and signal != "standing order" and paid[refund_key(rows[0])] * 2 < total:
            main = _usual_size(rows)
            if _signal(main):
                signal, hits = "monthly", main
        if signal:
            span = max(Decimal(1), *(months[tx.account] for tx in rows))
            amounts = [tx.amount_eur for tx in hits]
            monthly, was = total / span, None
            last = rows[-1].booked_date
            ended = _ended(signal, rows, max(ends[tx.account] for tx in rows if tx.booked_date == last))
            tail = amounts[-3:]
            if _monthly_cadence(hits) and (len(tail) == 3 or tail == tail[:1] * 2):
                monthly = median(tail)
                repeated = [a for a, g in groupby(amounts) if len(list(g)) >= 2]
                if len(repeated) >= 2 and repeated[-1] == monthly != repeated[-2]:
                    was = repeated[-2]
            found.append(Recurring(rows[-1].payee_norm, signal, total, monthly, monthly * 12,
                                   was, key, last if ended else None))
    return sorted(found, key=lambda r: (-abs(r.annual_eur), r.payee))
