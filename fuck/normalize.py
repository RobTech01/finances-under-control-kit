"""Normalize: payee cleanup, dedup and transfer netting.

Dedup runs before netting so a duplicated top-up cannot pair twice.

net() splits rows into flows, transfers and unmatched candidates.
Every input row lands in exactly one bucket.
The same rows in any order give the same result.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal

from fuck.model import Transaction

# Trailing reference noise: card suffixes (*0000) and dates.
# The dialects carry dates in three shapes: 12.07.2026, 2026-07-12, 01/06/2026.
_TRAILING_NOISE = re.compile(
    r"(?:\s+(?:\*\d+|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}))+$"
)


def clean_payee(raw: str) -> str:
    """Casefold, collapse whitespace and strip trailing reference noise."""
    return _TRAILING_NOISE.sub("", " ".join(raw.casefold().split()))


def dedup(transactions: Iterable[Transaction]) -> list[Transaction]:
    """Keep the first row per tx_id, in input order."""
    seen: set[str] = set()
    kept: list[Transaction] = []
    for tx in transactions:
        if tx.tx_id not in seen:
            seen.add(tx.tx_id)
            kept.append(tx)
    return kept


def normalize(transactions: Iterable[Transaction]) -> list[Transaction]:
    """Dedup, then fill payee_norm."""
    return [
        dataclasses.replace(tx, payee_norm=clean_payee(tx.payee_raw))
        for tx in dedup(transactions)
    ]


WINDOW_BUSINESS_DAYS = 4
TOLERANCE = Decimal("0.01")

# (source, booking_type.strip()) pairs that make a row a transfer
# candidate on their own.
# The PayPal label carries a trailing space in the export.
# TR withdrawals and TRANSFER_*_INBOUND qualify only through the
# self-IBAN rule, because they may involve third parties.
_TRANSFER_TYPES = {
    ("revolut", "TOPUP"),
    ("revolut", "TRANSFER"),
    ("tr", "CUSTOMER_INPAYMENT"),
    ("paypal", "Bank Deposit to PP Account"),
    ("paypal", "General Card Deposit"),  # Card funding (T0700). It pairs with the card debit.
}


# Sources whose transfer rows are found by booking type. Their files
# need no account number for that.
TYPED_SOURCES = frozenset(source for source, _ in _TRANSFER_TYPES)


# One-leg flows by (source, booking_type.strip()).
# The other side is not in the data (a non-EUR pocket, or the Depot that
# Portfolio Performance owns).
# These rows never pair, because any partner would be a coincidence.
_ONE_LEG_TYPES = {
    ("revolut", "EXCHANGE"): "Revolut FX",
    ("tr", "BUY"): "{account} to Depot",
    ("tr", "SELL"): "Depot to {account}",
}


@dataclass(frozen=True, slots=True)
class Transfer:
    route: str                       # "<debit account> to <credit account>", or the route of a rule.
    legs: tuple[Transaction, ...]    # (debit, credit) for a pair. One row for a one-leg rule.
    confirmed: bool = False          # The counterparty_iban of one leg is the account_iban of the other leg.


@dataclass(frozen=True, slots=True)
class Netted:
    flows: list[Transaction]         # They count toward income or expenses. The KPIs add up flows and unmatched rows.
    transfers: list[Transfer]
    unmatched: list[Transaction]     # No partner, no rule. They stay income or expense and Logs lists them.


def _key(tx: Transaction) -> tuple[date, str, str]:
    return (tx.booked_date, tx.source, tx.tx_id)


def business_days_between(a: date, b: date) -> int:
    """Count Mon to Fri days in (earlier, later]. There is no holiday calendar."""
    lo, hi = sorted((a, b))
    return sum(
        1
        for offset in range(1, (hi - lo).days + 1)
        if (lo + timedelta(days=offset)).weekday() < 5
    )


def _cents(amount: Decimal) -> int:
    # Floor, not round. Then magnitudes within 0.01 differ by at most one bucket.
    return int((abs(amount) * 100).to_integral_value(rounding=ROUND_FLOOR))


def _confirmed(a: Transaction, b: Transaction) -> bool:
    return (a.counterparty_iban is not None and a.counterparty_iban == b.account_iban) or (
        b.counterparty_iban is not None and b.counterparty_iban == a.account_iban
    )


def _pair(
    rows: list[Transaction], candidates: set[int], pool: set[int], strict: set[int]
) -> list[tuple[int, int]]:
    """Pair rows one to one: nearest date first over all edges, then key order.

    A strict candidate pairs only with another candidate.
    A holder name alone is too weak to claim an unrelated row of equal amount.

    rows are sorted by _key, so index order is the tie-break order.
    The code collects every edge before it fixes any pair.
    Greedy first-fit on equal amounts cross-pairs adjacent top-ups.
    """
    by_cents: dict[int, list[int]] = defaultdict(list)
    for j in sorted(pool):
        by_cents[_cents(rows[j].amount_eur)].append(j)

    edges: set[tuple[int, int, int]] = set()
    for i in sorted(candidates & pool):
        a = rows[i]
        c = _cents(a.amount_eur)
        for j in by_cents[c - 1] + by_cents[c] + by_cents[c + 1]:
            b = rows[j]
            if (
                b.account == a.account
                or (i in strict and j not in candidates)
                or (a.amount_eur > 0) == (b.amount_eur > 0)
                or abs(a.amount_eur + b.amount_eur) > TOLERANCE
                or abs((a.booked_date - b.booked_date).days) >= 7  # 7 days hold 5 weekdays.
            ):
                continue
            distance = business_days_between(a.booked_date, b.booked_date)
            if distance <= WINDOW_BUSINESS_DAYS:
                edges.add((distance, min(i, j), max(i, j)))

    used: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _, i, j in sorted(edges):
        if i not in used and j not in used:
            used.update((i, j))
            pairs.append((i, j))
    return pairs


def is_paypal_funding(tx: Transaction) -> bool:
    """Say if a row is a bank debit to PayPal. Bank rows (camt, DKB) carry account_iban."""
    return (
        tx.account_iban is not None
        and tx.amount_eur is not None
        and tx.amount_eur < 0
        and "paypal" in tx.payee_raw.casefold()
    )


def _one_leg_route(tx: Transaction, paypal_span: tuple[date, date] | None) -> str | None:
    """Return the route for a row that is a transfer without a partner, else None.

    Bank rows (camt, DKB) carry account_iban.
    So it marks the Giro debit that funds PayPal.
    The PayPal-side purchase is the real expense.
    That purchase is in the data only inside the span of the PayPal export.
    The bank books up to WINDOW_BUSINESS_DAYS after PayPal.
    Outside the span, the debit stays spending.
    A EUR debit on an EXCHANGE row is spending.
    It is the only EUR record of foreign spending.
    """
    key = (tx.source, tx.booking_type.strip())
    if key == ("revolut", "EXCHANGE") and tx.amount_eur is not None and tx.amount_eur < 0:
        return None
    if key == ("paypal", "General Card Deposit"):
        return "Card to PayPal"
    template = _ONE_LEG_TYPES.get(key)
    if template is not None:
        return template.format(account=tx.account)
    if (
        paypal_span is not None
        and is_paypal_funding(tx)
        and paypal_span[0] <= tx.booked_date
        and (tx.booked_date <= paypal_span[1]
             or business_days_between(paypal_span[1], tx.booked_date) <= WINDOW_BUSINESS_DAYS)
    ):
        return f"{tx.account} to PayPal"
    return None


def _words(name: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", name.casefold()))


def _own_route(tx: Transaction, self_ibans: dict[str, str]) -> str:
    other = self_ibans.get(tx.counterparty_iban or "", "own account")
    if tx.amount_eur > 0:
        return f"{other} to {tx.account}"
    return f"{tx.account} to {other}"


def net(transactions: Iterable[Transaction]) -> Netted:
    """Split rows into flows, transfers and unmatched candidates.

    Own money is never income or spending.
    A row is a transfer, even when its other leg is missing, in two cases.
    Case 1: its counterparty IBAN is an exported account.
    Case 2: its payee carries a holder name learned from such rows.
    A holder name has two words or more.
    Either name must lie inside the other.
    A payee that is only the booking type is no name.
    """
    rows = sorted(transactions, key=_key)
    self_ibans = {tx.account_iban: tx.account for tx in rows if tx.account_iban}
    own_names = {
        _words(tx.payee_raw)
        for tx in rows
        if tx.counterparty_iban in self_ibans and tx.payee_raw != tx.booking_type
    }
    own = set()
    for i, tx in enumerate(rows):
        words = _words(tx.payee_raw)
        if tx.counterparty_iban in self_ibans or any(
            len(n & words) >= 2 and (n <= words or words <= n) for n in own_names
        ):
            own.add(i)
    paypal_days = [tx.booked_date for tx in rows if tx.source == "paypal"]
    paypal_span = (min(paypal_days), max(paypal_days)) if paypal_days else None
    candidates = {
        i
        for i, tx in enumerate(rows)
        if i in own or (tx.source, tx.booking_type.strip()) in _TRANSFER_TYPES
    }
    pool = {
        i
        for i, tx in enumerate(rows)
        if tx.amount_eur is not None
        and tx.amount_eur != 0
        and (tx.source, tx.booking_type.strip()) not in _ONE_LEG_TYPES
    }

    transfers: list[Transfer] = []
    paired: set[int] = set()
    by_name = {i for i in own if rows[i].counterparty_iban not in self_ibans}
    for i, j in _pair(rows, candidates, pool, by_name):
        debit, credit = sorted((rows[i], rows[j]), key=lambda tx: tx.amount_eur)
        transfers.append(
            Transfer(
                route=f"{debit.account} to {credit.account}",
                legs=(debit, credit),
                confirmed=_confirmed(debit, credit),
            )
        )
        paired.update((i, j))

    flows: list[Transaction] = []
    unmatched: list[Transaction] = []
    for i, tx in enumerate(rows):
        if i in paired:
            continue
        route = _one_leg_route(tx, paypal_span)
        if route is None and i in own and tx.amount_eur is not None:
            route = _own_route(tx, self_ibans)
        if route is not None:
            transfers.append(Transfer(route=route, legs=(tx,)))
        elif i in candidates:
            unmatched.append(tx)
        else:
            flows.append(tx)

    transfers.sort(key=lambda t: _key(t.legs[0]))
    return Netted(flows=flows, transfers=transfers, unmatched=unmatched)


@dataclass(frozen=True, slots=True)
class NettingSummary:
    moves: dict[str, Decimal]        # EUR moved per route, largest first.
    pairs: int
    confirmed: int
    one_leg: int
    unmatched: list[Transaction]


def summarize(netted: Netted) -> NettingSummary:
    """Return route totals and counts for the report. Rows with a None amount are skipped."""
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    pairs = confirmed = one_leg = 0
    for transfer in netted.transfers:
        if len(transfer.legs) == 2:
            pairs += 1
            confirmed += transfer.confirmed
        else:
            one_leg += 1
        amount = transfer.legs[0].amount_eur  # The debit leg for a pair.
        if amount is not None:
            totals[transfer.route] += abs(amount)
    moves = dict(sorted(totals.items(), key=lambda kv: (-kv[1], kv[0])))
    return NettingSummary(
        moves=moves, pairs=pairs, confirmed=confirmed, one_leg=one_leg,
        unmatched=list(netted.unmatched),
    )
