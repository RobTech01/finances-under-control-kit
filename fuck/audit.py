"""Audit: read every export file, then compute what the page shows. Nothing prints here."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from fuck import dialects, kpis
from fuck.detect import MONTHLY_GAP_DAYS, MONTHLY_MIN_HITS, Recurring, group_key, merchant, recurring, refund_key
from fuck.model import ParseResult, Transaction
from fuck.normalize import TYPED_SOURCES, NettingSummary, is_paypal_funding, net, normalize, summarize

DAYS_PER_MONTH = Decimal("30.4375")  # 365.25 / 12
EXPORT_SUFFIXES = (".csv", ".xml")
MAX_GAP = 31  # Days without a row between two files of one source. More is a hole.


class InputError(Exception):
    """One ready-to-print entry for each file that could not be read."""

    def __init__(self, failures: list[str]) -> None:
        super().__init__("\n\n".join(failures))
        self.failures = failures


@dataclass(frozen=True)
class FileFacts:
    name: str
    dialect: str
    accounts: tuple[str, ...]
    first: date | None
    last: date | None
    rows: int
    skipped: dict[str, int]          # Rows per reason.
    no_eur: dict[str, int]           # Rows without amount_eur, per currency.
    notes: tuple[str, ...]           # Logs lines: what limits trust in its rows.


@dataclass(frozen=True)
class Audit:
    run_date: date
    files: tuple[FileFacts, ...]
    ignored: tuple[str, ...]         # Files in a folder that are no exports.
    duplicates: int                  # Rows dropped as duplicates across files.
    overlaps: tuple[tuple[str, str, date, date], ...]  # Files that share dates and whose rows may not dedup.
    paypal_spending: Decimal         # Bank debits to PayPal that stay counted as spending.
    paypal_gaps: tuple[tuple[date, date, Decimal], ...]  # Part of it: (last day before, first day after, EUR).
    unseen: tuple[tuple[str, Decimal], ...]  # (hint, EUR paid there) per format with no file.
    rows: int                        # Transactions after dedup.
    first: date | None
    last: date | None
    months: Decimal                  # Covered days divided by DAYS_PER_MONTH.
    rate: Decimal | None
    rate_band: str
    streams: dict[str, Decimal]      # Share of income per payee, largest first.
    netting: NettingSummary
    fixed: tuple[Recurring, ...]     # Running recurring debits, largest annual cost first.
    fixed_ratio: Decimal | None
    fixed_band: str
    income_basis: str                # What the ratio divides by: "regular pay" or "all income".
    monthly_income: Decimal          # Its EUR per month.
    margin: Decimal | None           # Per month, at current prices. None without clear regular pay.
    payees: tuple[tuple[str, Decimal, Decimal, int], ...]  # (payee, EUR spent, share, payments)
    ended: tuple[Recurring, ...] = ()  # Stopped costs and pay. They stay out of ratio and margin.


PAYEES_SHOWN = 10  # The rest collapse into one "N more payees" line.


def _sum(amounts) -> Decimal:
    return sum(amounts, Decimal(0))


def _refunded(flows: list[Transaction]) -> dict[int, Decimal]:
    """Return the EUR of each credit (by id) that undoes spending.

    A credit undoes debits with the same _key, up to their sum, earliest credits first.
    The rest stays income. Unnamed rows never net.
    Friend pay-backs net too, when the payee reads the same in both directions.
    Revolut writes "To X" for money out, so there they may not net.
    """
    left: dict[str, Decimal] = defaultdict(Decimal)
    for tx in flows:
        if tx.amount_eur < 0 and refund_key(tx):
            left[refund_key(tx)] -= tx.amount_eur
    out = {}
    for tx in sorted((tx for tx in flows if tx.amount_eur > 0), key=lambda tx: tx.booked_date):
        key = refund_key(tx)
        if key and (part := min(tx.amount_eur, left[key])) > 0:
            left[key] -= part
            out[id(tx)] = part
    return out


def _pay(found: list[Recurring], pool: list[Transaction], own: dict[int, Decimal]) -> tuple[Decimal, bool, bool]:
    """Return the running pay per month, if a larger pay was missed, and if a larger pay has stopped.

    A small credit must not stand in for a salary. The files do not show if a new job or no job follows.
    """
    dates: dict[str, list[date]] = defaultdict(list)
    for tx in pool:
        if tx.amount_eur > 0:
            dates[group_key(tx)].append(tx.booked_date)
    running = [r for r in found if not r.ended]
    pay = _sum(r.monthly_eur for r in running)
    largest = max(running, key=lambda r: r.monthly_eur, default=None)
    # A running pay that began when another one ended follows it, unless it is less than a third.
    lost = max((r.monthly_eur for r in found if r.ended and not any(
        min(dates[p.key]) > r.ended - timedelta(days=MONTHLY_GAP_DAYS[1]) and p.monthly_eur * 3 >= r.monthly_eur
        for p in running)), default=Decimal(0))
    # Compare the other income with the pay, month by month, so a few large one-off payments prove nothing.
    # Income that stopped when the running pay began proves nothing either.
    start = min(dates[largest.key]) if largest else date.min
    keys = {r.key for r in found}
    other: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for tx in pool:
        if tx.amount_eur > 0:
            other[tx.booked_date.year, tx.booked_date.month] += 0 if group_key(tx) in keys else own[id(tx)]
    more = [month for month, eur in other.items() if eur > max(pay, lost)]
    missed = (len(more) >= max(MONTHLY_MIN_HITS, len(other) / 4)
              and sum(month >= (start.year, start.month) for month in more) >= 2)
    return pay, missed, not missed and lost > (largest.monthly_eur if largest else 0)


def _payees(pool: list[Transaction], fixed: tuple[Recurring, ...]) -> tuple[tuple[str, Decimal, Decimal, int], ...]:
    """Return the largest payees outside fixed costs, net of refunds."""
    fixed_keys = {r.key for r in fixed}
    groups: dict[str, list[Transaction]] = defaultdict(list)
    for tx in pool:
        if not (tx.amount_eur < 0 and group_key(tx) in fixed_keys):
            groups[refund_key(tx)].append(tx)
    spent = sorted(
        ((-sum(tx.amount_eur for tx in rows), merchant(rows[-1].payee_norm),
          sum(tx.amount_eur < 0 for tx in rows)) for rows in groups.values()),
        key=lambda g: (-g[0], g[1]))
    spent = [g for g in spent if g[0] > 0]
    total = _sum(g[0] for g in spent)
    shown, rest = spent[:PAYEES_SHOWN], spent[PAYEES_SHOWN:]
    if rest:
        shown.append((_sum(g[0] for g in rest), f"{len(rest)} more payee{'s' * (len(rest) != 1)}", sum(g[2] for g in rest)))
    return tuple((name, eur, eur / total, n) for eur, name, n in shown)


def _expand(paths: list[Path]) -> tuple[list[Path], list[str]]:
    """Return the files to read and the names in folder arguments that are not exports."""
    files: list[Path] = []
    ignored: list[str] = []
    for path in paths:
        if not path.is_dir():
            files.append(path)
            continue
        for f in sorted(path.iterdir()):
            if f.name.startswith("."):
                continue
            (files if f.suffix.lower() in EXPORT_SUFFIXES else ignored).append(f)
    return files, [f.name for f in ignored]


def _unseen(pool: list[Transaction], read: set[str]) -> tuple[tuple[str, Decimal], ...]:
    """Return (hint, EUR) for each format with no file whose hint word the debits still name."""
    found = []
    for name, dialect in dialects.REGISTRY.items():
        hint = dialect.INFO.hint
        if not hint or name in read:
            continue
        word = re.compile(rf"\b{re.escape(hint)}\b", re.IGNORECASE)  # "Revolution" is no hint.
        paid = -_sum(tx.amount_eur for tx in pool  # The PayPal line of the report names PayPal funding.
                     if tx.amount_eur < 0 and word.search(tx.payee_raw) and not is_paypal_funding(tx))
        if paid:
            found.append((hint, paid))
    return tuple(found)


def file_facts(name: str, result: ParseResult) -> FileFacts:
    txs = result.transactions
    checked = result.checked if result.checked is not None else dialects.REGISTRY[result.dialect].INFO.checked
    notes = [] if checked else ["not yet checked on a real file"]
    # Transfers show by account number, or by booking type for TYPED_SOURCES.
    if txs and not any(tx.account_iban for tx in txs) and not {tx.source for tx in txs} & TYPED_SOURCES:
        notes += ["This file names no account number. The tool may miss",
                  "transfers between this account and your other accounts."]
    notes += result.notes
    days = [tx.booked_date for tx in txs]
    return FileFacts(
        name=name,
        dialect=result.dialect,
        accounts=tuple(sorted({tx.account for tx in txs})),
        first=min(days, default=None),
        last=max(days, default=None),
        rows=len(txs),
        skipped=dict(sorted(Counter(row.reason for row in result.skipped).items())),
        no_eur=dict(sorted(Counter(tx.currency for tx in txs if tx.amount_eur is None).items())),
        notes=tuple(notes),
    )


def _may_repeat(a: FileFacts, b: FileFacts) -> bool:
    """Say if two files may hold the same rows under different ids."""
    if a.dialect == b.dialect == "revolut":  # The id holds a running balance, and that can shift.
        return a.accounts == b.accounts
    # The id holds the account name, and only one of the two files has it.
    return a.dialect == b.dialect == "n26" and (a.accounts == ("N26",)) != (b.accounts == ("N26",))


def _overlaps(files: list[FileFacts]) -> tuple[tuple[str, str, date, date], ...]:
    dated = [f for f in files if f.first]
    return tuple(
        (a.name, b.name, max(a.first, b.first), min(a.last, b.last))
        for i, a in enumerate(dated) for b in dated[i + 1:]
        if _may_repeat(a, b) and max(a.first, b.first) <= min(a.last, b.last)
    )


def gaps(spans: Iterable[tuple[date, date]]) -> list[tuple[date, date]]:
    """Return (last day before, first day after) for each hole between the files of one source."""
    found, end = [], None
    for first, last in sorted(spans):
        if end and (first - end).days > MAX_GAP:
            found.append((end, first))
        end = max(end or last, last)
    return found


def months_between(first: date, last: date) -> Decimal:
    return Decimal((last - first).days + 1) / DAYS_PER_MONTH


def audit(paths: list[Path], today: date | None = None) -> Audit:
    """Read all files, or raise one InputError that lists every failure."""
    files, ignored = _expand(paths)
    results, failures = [], []
    for f in files:
        try:
            results.append(dialects.parse_file(f))
        except dialects.UnknownDialectError as e:
            failures.append(str(e))
        except UnicodeDecodeError:
            failures.append(f"cannot read {f.name}: not UTF-8 text")
        except (OSError, ET.ParseError) as e:
            failures.append(f"cannot read {f.name}: {e}")
    if failures:
        raise InputError(failures)

    rows = normalize(tx for r in results for tx in r.transactions)
    facts = [file_facts(f.name, r) for f, r in zip(files, results)]
    paypal_gaps = gaps((f.first, f.last) for f in facts if f.dialect == "paypal" and f.first)
    netted = net(rows, paypal_gaps)
    pool = [tx for tx in netted.flows + netted.unmatched if tx.amount_eur is not None]
    flows = [tx for tx in netted.flows if tx.amount_eur is not None]
    spans: dict[str, list[date]] = defaultdict(list)
    for tx in rows:
        spans[tx.account].append(tx.booked_date)
    acct_months = {acct: months_between(min(d), max(d)) for acct, d in spans.items()}
    # Detection runs before refunds net, so a refund never removes a pay hit.
    found = recurring(pool, acct_months, {acct: max(d) for acct, d in spans.items()})
    # A refund lowers spending and is no income. Pay is never a refund.
    # So a recurring credit nets only when its key also recurs as a cost, like a subscription.
    pay = {r.key for r in found if r.sum_eur > 0} - {r.key for r in found if r.sum_eur < 0}
    refunded = _refunded([tx for tx in flows if not (tx.amount_eur > 0 and group_key(tx) in pay)])
    own = {id(tx): tx.amount_eur - refunded.get(id(tx), 0) for tx in pool if tx.amount_eur > 0}
    income = _sum(own.values())
    expenses = -_sum(tx.amount_eur for tx in pool if tx.amount_eur < 0) - _sum(refunded.values())
    by_payee: dict[str, Decimal] = defaultdict(Decimal)
    for tx in pool:
        if own.get(id(tx), 0) > 0:
            by_payee[tx.payee_norm] += own[id(tx)]
    first = min((tx.booked_date for tx in rows), default=None)
    last = max((tx.booked_date for tx in rows), default=None)
    rate = kpis.savings_rate(income, expenses)
    months = months_between(first, last) if first else Decimal(0)
    # A credit series that is only refunds is no pay.
    found = [r for r in found if not (r.sum_eur > 0 and all(
        own[id(tx)] == 0 for tx in pool if tx.amount_eur > 0 and group_key(tx) == r.key))]
    ended = tuple(r for r in found if r.ended)
    running = [r for r in found if not r.ended]
    fixed = tuple(r for r in running if r.sum_eur < 0)
    fixed_costs = -_sum(r.monthly_eur for r in fixed)
    # Each account divides by its own months, because exports may cover different spans.
    all_income = _sum(own[id(tx)] / max(Decimal(1), acct_months[tx.account]) for tx in pool if tx.amount_eur > 0)
    running_pay, missed, stopped = _pay([r for r in found if r.sum_eur > 0], pool, own)
    clear = running_pay > 0 and not missed and not stopped
    monthly_income = running_pay if clear else all_income
    fixed_ratio = None if stopped else kpis.fixed_cost_ratio(fixed_costs, monthly_income)
    # flows, not pool: a savings pocket or a top-up is no payee. An ended contract is none either.
    payees = _payees(flows, fixed + tuple(r for r in ended if r.sum_eur < 0))
    return Audit(
        run_date=today or date.today(),
        files=tuple(facts),
        ignored=tuple(ignored),
        duplicates=sum(f.rows for f in facts) - len(rows),
        overlaps=_overlaps(facts),
        paypal_spending=-_sum(tx.amount_eur for tx in pool if is_paypal_funding(tx)),
        paypal_gaps=tuple((a, b, eur) for a, b in paypal_gaps if (eur := -_sum(  # A quiet time is no proof.
            tx.amount_eur for tx in pool if is_paypal_funding(tx) and a < tx.booked_date < b))),
        unseen=_unseen(pool, {f.dialect for f in facts}),
        rows=len(rows),
        first=first,
        last=last,
        months=months,
        rate=rate,
        rate_band=kpis.savings_rate_band(rate) if rate is not None else "n/a",
        streams=kpis.income_streams(by_payee),
        netting=summarize(netted),
        fixed=fixed,
        fixed_ratio=fixed_ratio,
        fixed_band=(kpis.fixed_cost_band(fixed_ratio) if fixed_ratio is not None
                    else f"{'larger pay has ended' if running_pay else 'no running pay'}, see Fixed" if stopped else "n/a"),
        income_basis="regular pay" if clear else "all income",
        monthly_income=monthly_income,
        margin=kpis.recurring_margin(running_pay, fixed_costs) if clear else None,
        payees=payees,
        ended=ended,
    )
