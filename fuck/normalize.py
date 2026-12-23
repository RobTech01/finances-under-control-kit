"""Normalize: payee cleanup, dedup and transfer netting.

Dedup runs first, so a duplicated top-up cannot pair twice.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal

from fuck.model import Transaction

WINDOW_BUSINESS_DAYS = 4
TOLERANCE = Decimal("0.01")

# (source, booking type) pairs that make a row a transfer candidate on their own.
# TR withdrawals and TRANSFER_*_INBOUND may involve third parties, so only an own IBAN counts there.
_TRANSFER_TYPES = {
    ("revolut", "TOPUP"),
    ("revolut", "TRANSFER"),
    ("tr", "CUSTOMER_INPAYMENT"),
    ("paypal", "Bank Deposit to PP Account"),
    ("paypal", "General Card Deposit"),
}
# Files of these sources need no account number to show their transfers.
TYPED_SOURCES = frozenset(source for source, _ in _TRANSFER_TYPES)

# Moves whose other side is never in the data: a non-EUR pocket, or the Depot.
# They never pair, because any partner would be a coincidence.
_ONE_LEG_TYPES = {
    ("revolut", "EXCHANGE"): "Revolut FX",
    ("tr", "BUY"): "{account} to Depot",
    ("tr", "SELL"): "Depot to {account}",
}

# Card suffixes (*0000) and dates: 12.07.2026, 2026-07-12, 01/06/2026.
_TRAILING_NOISE = re.compile(
    r"(?:\s+(?:\*\d+|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}))+$"
)


def clean_payee(raw: str) -> str:
    return _TRAILING_NOISE.sub("", " ".join(raw.casefold().split()))


def dedup(transactions: Iterable[Transaction]) -> list[Transaction]:
    """Keep the first row per tx_id, in input order."""
    first: dict[str, Transaction] = {}
    for tx in transactions:
        first.setdefault(tx.tx_id, tx)
    return list(first.values())


def normalize(transactions: Iterable[Transaction]) -> list[Transaction]:
    """Dedup, then fill payee_norm."""
    return [dataclasses.replace(tx, payee_norm=clean_payee(tx.payee_raw)) for tx in dedup(transactions)]


@dataclass(frozen=True, slots=True)
class Transfer:
    route: str                       # "<debit account> to <credit account>", or the route of a rule.
    legs: tuple[Transaction, ...]    # (debit, credit) for a pair, else one row.
    confirmed: bool = False          # One leg names the IBAN of the other.


@dataclass(frozen=True, slots=True)
class Netted:
    flows: list[Transaction]         # Income and expenses.
    transfers: list[Transfer]
    unmatched: list[Transaction]     # Candidates with no partner. They still count as income or expense.


def _key(tx: Transaction) -> tuple[date, str, str]:
    return (tx.booked_date, tx.source, tx.tx_id)


def _type(tx: Transaction) -> tuple[str, str]:
    return (tx.source, tx.booking_type.strip())  # The PayPal labels carry a trailing space.


def business_days_between(a: date, b: date) -> int:
    """Count Mon to Fri days in (earlier, later]. There is no holiday calendar."""
    lo, hi = sorted((a, b))
    return sum((lo + timedelta(days=n)).weekday() < 5 for n in range(1, (hi - lo).days + 1))


def _cents(amount: Decimal) -> int:
    # Floor, not round, so amounts within 0.01 differ by at most one bucket.
    return int((abs(amount) * 100).to_integral_value(rounding=ROUND_FLOOR))


def _confirmed(a: Transaction, b: Transaction) -> bool:
    return (a.counterparty_iban is not None and a.counterparty_iban == b.account_iban) or (
        b.counterparty_iban is not None and b.counterparty_iban == a.account_iban
    )


def _pair(
    rows: list[Transaction], candidates: set[int], pool: set[int], strict: set[int]
) -> list[tuple[int, int]]:
    """Pair rows one to one, nearest date first, then in row order.

    All edges come first, because first-fit cross-pairs adjacent top-ups of equal amount.
    A strict candidate has only a holder name, so it pairs only with another candidate.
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
    """Say if a row is a bank debit to PayPal. The typed sources pay by card, so their rows stay."""
    return (
        tx.source not in TYPED_SOURCES
        and tx.amount_eur is not None
        and tx.amount_eur < 0
        and "paypal" in tx.payee_raw.casefold()
    )


def _one_leg_route(tx: Transaction, paypal_spans: Sequence[tuple[date, date]]) -> str | None:
    """Return the route of a transfer that needs no partner, else None.

    A bank debit to PayPal is a transfer only while a PayPal export covers its date.
    There the purchase itself is in the data. Outside, the debit is the only record and stays spending.
    The bank books up to WINDOW_BUSINESS_DAYS after PayPal.
    Known limit: a later booking of the last purchase before a gap, or before the end, counts twice.
    """
    key = _type(tx)
    if key == ("revolut", "EXCHANGE") and tx.amount_eur is not None and tx.amount_eur < 0:
        return None  # The only EUR record of foreign spending.
    if key == ("paypal", "General Card Deposit"):
        return "Card to PayPal"
    template = _ONE_LEG_TYPES.get(key)
    if template is not None:
        return template.format(account=tx.account)
    if is_paypal_funding(tx) and any(
        first <= tx.booked_date
        and (tx.booked_date <= last or business_days_between(last, tx.booked_date) <= WINDOW_BUSINESS_DAYS)
        for first, last in paypal_spans
    ):
        return f"{tx.account} to PayPal"
    return None


def _words(name: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", name.casefold()))


def _own_route(tx: Transaction, self_ibans: dict[str, str]) -> str:
    other = self_ibans.get(tx.counterparty_iban or "", "own account")
    return f"{other} to {tx.account}" if tx.amount_eur > 0 else f"{tx.account} to {other}"


def net(transactions: Iterable[Transaction], paypal_gaps: Iterable[tuple[date, date]] = ()) -> Netted:
    """Split rows into flows, transfers and unmatched candidates. The input order does not matter.

    paypal_gaps holds (last day before, first day after) for each hole between the PayPal files.
    Own money is never income or spending, even when its other leg is missing.
    A row is own money when its counterparty IBAN is an exported account.
    Such rows also teach the holder names. A payee that holds one, or lies inside one, is own money too.
    Both must share two words or more.
    """
    rows = sorted(transactions, key=_key)
    self_ibans = {tx.account_iban: tx.account for tx in rows if tx.account_iban}
    own_names = {
        _words(tx.payee_raw)
        for tx in rows
        if tx.counterparty_iban in self_ibans and tx.payee_raw != tx.booking_type  # A type is no name.
    }
    own = set()
    for i, tx in enumerate(rows):
        words = _words(tx.payee_raw)
        if tx.counterparty_iban in self_ibans or any(
            len(n & words) >= 2 and (n <= words or words <= n) for n in own_names
        ):
            own.add(i)
    paypal_days = [tx.booked_date for tx in rows if tx.source == "paypal"]
    edges = sorted(d for gap in paypal_gaps for d in gap)
    edges = [min(paypal_days), *edges, max(paypal_days)] if paypal_days else []
    paypal_spans = list(zip(edges[::2], edges[1::2]))
    candidates = {
        i
        for i, tx in enumerate(rows)
        if i in own or _type(tx) in _TRANSFER_TYPES
    }
    pool = {
        i
        for i, tx in enumerate(rows)
        if tx.amount_eur and _type(tx) not in _ONE_LEG_TYPES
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
        route = _one_leg_route(tx, paypal_spans)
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
    """Return route totals and counts for the report."""
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for transfer in netted.transfers:
        amount = transfer.legs[0].amount_eur
        if amount is not None:
            totals[transfer.route] += abs(amount)
    pairs = sum(len(t.legs) == 2 for t in netted.transfers)
    return NettingSummary(
        moves=dict(sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))),
        pairs=pairs,
        confirmed=sum(t.confirmed for t in netted.transfers),
        one_leg=len(netted.transfers) - pairs,
        unmatched=netted.unmatched,
    )
