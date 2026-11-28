"""Audit: read export files, check them all, compute what the page shows.

All file I/O and arithmetic live here; nothing prints and nothing exits.
report.render() formats an Audit, fuck/__main__.py maps it to streams
and exit codes. Income and expenses aggregate flows + unmatched with an EUR
amount; a refund lowers expenses, not income (see _refunded).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from fuck import dialects, kpis
from fuck.detect import Recurring, group_key, recurring
from fuck.model import Transaction
from fuck.normalize import NettingSummary, is_paypal_funding, net, normalize, summarize

DAYS_PER_MONTH = Decimal("30.4375")  # 365.25 / 12
EXPORT_SUFFIXES = (".csv", ".xml")


class InputError(Exception):
    """Every file that could not be read; one ready-to-print entry each."""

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
    skipped: dict[str, int]          # reason -> rows, sorted by reason
    no_eur: dict[str, int]           # currency -> rows without amount_eur
    checked: bool                    # the format was read on a real file; False earns a Logs line


@dataclass(frozen=True)
class Audit:
    run_date: date
    files: tuple[FileFacts, ...]
    missing: tuple[str, ...]         # dialects with no file in the input
    ignored: tuple[str, ...]         # other names in folder arguments, dotfiles excluded
    duplicates: int                  # rows dropped as duplicates across files
    overlaps: tuple[tuple[str, str, date, date], ...]  # Revolut files of one account sharing dates
    paypal_spending: Decimal         # bank debits to PayPal left counted as spending
    rows: int                        # transactions after dedup; 0 means nothing to report
    first: date | None
    last: date | None
    months: Decimal                  # covered days / DAYS_PER_MONTH
    rate: Decimal | None
    rate_band: str
    streams: dict[str, Decimal]      # payee_norm of credits -> share of their unrefunded part, largest first
    netting: NettingSummary
    fixed: tuple[Recurring, ...]     # running recurring debits, largest annual cost first
    fixed_ratio: Decimal | None
    fixed_band: str
    margin: Decimal                  # recurring income - fixed costs, per month at current prices
    payees: tuple[tuple[str, Decimal, Decimal, int], ...]  # (payee, EUR spent, share, payments)
    ended: tuple[Recurring, ...] = ()  # stopped costs and pay, out of ratio and margin


PAYEES_SHOWN = 10  # the rest collapse into one "N more payees" line


def _merchant(payee: str) -> str:
    """Cut a card descriptor's order reference ("amzn mktp de*ab12" to
    "amzn mktp de"); PayPal names the merchant after the star instead."""
    head, _, tail = (part.strip() for part in payee.partition("*"))
    if head == "paypal" and tail:
        return tail
    return head or payee


def _key(tx: Transaction) -> str:
    """The key refunds net under: mandate, else merchant ("" when unnamed)."""
    return tx.mandate_ref or _merchant(tx.payee_norm)


def _refunded(flows: list[Transaction]) -> dict[int, Decimal]:
    """EUR of each credit (by id) that undoes spending: a credit under the
    _key of debits in the window, up to their sum, earliest credits first.
    The rest stays income. Unnamed rows share no key, so they never
    net. Friend pay-backs net too; that needs one payee name both
    ways, as camt gives, while Revolut writes "To X" out and its
    incoming wording is unverified. Flows only, as _payees nets:
    an unmatched transfer candidate stays income or spending. A refund of
    a fixed cost lowers spending too, though section 5 lists no fixed costs."""
    left: dict[str, Decimal] = defaultdict(Decimal)
    for tx in flows:
        if tx.amount_eur < 0 and _key(tx):
            left[_key(tx)] -= tx.amount_eur
    out = {}
    for tx in sorted((tx for tx in flows if tx.amount_eur > 0), key=lambda tx: tx.booked_date):
        key = _key(tx)
        if key and (part := min(tx.amount_eur, left[key])) > 0:
            left[key] -= part
            out[id(tx)] = part
    return out


def _payees(pool: list[Transaction], fixed: tuple[Recurring, ...]):
    """Largest variable payees: spending outside fixed costs, grouped by
    mandate, else by merchant, refunds netted; groups that net to income
    drop out."""
    fixed_keys = {r.key for r in fixed}
    groups: dict[str, list[Transaction]] = defaultdict(list)
    for tx in pool:
        if not (tx.amount_eur < 0 and group_key(tx) in fixed_keys):
            groups[_key(tx)].append(tx)
    spent = sorted(
        ((-sum(tx.amount_eur for tx in rows), _merchant(rows[-1].payee_norm),
          sum(tx.amount_eur < 0 for tx in rows)) for rows in groups.values()),
        key=lambda g: (-g[0], g[1]))
    spent = [g for g in spent if g[0] > 0]
    total = sum((g[0] for g in spent), Decimal("0"))
    shown, rest = spent[:PAYEES_SHOWN], spent[PAYEES_SHOWN:]
    if rest:
        shown.append((sum(g[0] for g in rest), f"{len(rest)} more payee{'s' * (len(rest) != 1)}", sum(g[2] for g in rest)))
    return tuple((name, eur, eur / total, n) for eur, name, n in shown)


def _expand(paths: list[Path]) -> tuple[list[Path], list[str]]:
    """Files to read, and names in folder arguments that are not exports."""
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


def _facts(path: Path, result) -> FileFacts:
    txs = result.transactions
    with open(path, "rb") as fh:
        dialect = dialects.sniff(fh.read(dialects.SNIFF_BYTES))
    checked = result.checked if result.checked is not None else dialects.REGISTRY[dialect].INFO.checked
    days = [tx.booked_date for tx in txs]
    return FileFacts(
        name=path.name,
        dialect=dialect,
        accounts=tuple(sorted({tx.account for tx in txs})),
        first=min(days, default=None),
        last=max(days, default=None),
        rows=len(txs),
        skipped=dict(sorted(Counter(row.reason for row in result.skipped).items())),
        no_eur=dict(sorted(Counter(tx.currency for tx in txs if tx.amount_eur is None).items())),
        checked=checked,
    )


def _overlaps(files: list[FileFacts]) -> tuple[tuple[str, str, date, date], ...]:
    revolut = [f for f in files if f.dialect == "revolut" and f.first]
    return tuple(
        (a.name, b.name, max(a.first, b.first), min(a.last, b.last))
        for i, a in enumerate(revolut) for b in revolut[i + 1:]
        if a.accounts == b.accounts and max(a.first, b.first) <= min(a.last, b.last)
    )


def _months(first: date, last: date) -> Decimal:
    return Decimal((last - first).days + 1) / DAYS_PER_MONTH


def audit(paths: list[Path], today: date | None = None) -> Audit:
    """Parse every file first; raise InputError listing all failures."""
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
    netted = net(rows)
    pool = [tx for tx in netted.flows + netted.unmatched if tx.amount_eur is not None]
    flows = [tx for tx in netted.flows if tx.amount_eur is not None]
    facts = [_facts(f, r) for f, r in zip(files, results)]
    spans: dict[str, list[date]] = defaultdict(list)
    for tx in rows:
        spans[tx.account].append(tx.booked_date)
    acct_months = {acct: _months(min(d), max(d)) for acct, d in spans.items()}
    # Detection sees every credit at full amount, so a refund never removes a pay hit.
    found = recurring(pool, acct_months, {acct: max(d) for acct, d in spans.items()})
    # A refund undoes spending, it is no income: each credit counts
    # only with what is left after its refunded part. Pay is never a
    # refund of a payment to the employer: a recurring credit series
    # nets only where the same key also recurs as a cost, as refunds of
    # a subscription do.
    pay = {r.key for r in found if r.sum_eur > 0} - {r.key for r in found if r.sum_eur < 0}
    refunded = _refunded([tx for tx in flows if not (tx.amount_eur > 0 and group_key(tx) in pay)])
    own = {id(tx): tx.amount_eur - refunded.get(id(tx), 0) for tx in pool if tx.amount_eur > 0}
    income = sum(own.values(), Decimal("0"))
    expenses = (-sum((tx.amount_eur for tx in pool if tx.amount_eur < 0), Decimal("0"))
                - sum(refunded.values(), Decimal("0")))
    by_payee: dict[str, Decimal] = defaultdict(Decimal)
    for tx in pool:
        if own.get(id(tx), 0) > 0:
            by_payee[tx.payee_norm] += own[id(tx)]
    first = min((tx.booked_date for tx in rows), default=None)
    last = max((tx.booked_date for tx in rows), default=None)
    rate = kpis.savings_rate(income, expenses)
    months = _months(first, last) if first else Decimal(0)
    # A credit series that is wholly refunds is no pay.
    found = [r for r in found if not (r.sum_eur > 0 and all(
        own[id(tx)] == 0 for tx in pool if tx.amount_eur > 0 and group_key(tx) == r.key))]
    ended = tuple(r for r in found if r.ended)
    running = [r for r in found if not r.ended]
    fixed = tuple(r for r in running if r.sum_eur < 0)
    # Current monthly prices.
    fixed_costs = -sum((r.monthly_eur for r in fixed), Decimal("0"))
    # Income per month divides by each account's own months, as detect.py
    # does, so exports covering different spans stay on one basis.
    monthly_income = sum((own[id(tx)] / max(Decimal(1), acct_months[tx.account])
                          for tx in pool if tx.amount_eur > 0), Decimal("0"))
    recurring_income = sum((r.monthly_eur for r in running if r.sum_eur > 0), Decimal("0"))
    # Pay at its current price when found, else all income.
    # Ended pay counts as found, so a stopped salary never returns as income.
    pay_found = any(r.sum_eur > 0 for r in found)
    fixed_ratio = kpis.fixed_cost_ratio(fixed_costs, recurring_income if pay_found else monthly_income)
    # Unmatched transfer candidates (a savings pocket, a top-up) are no payee;
    # ended contracts are no variable spending either.
    payees = _payees(flows, fixed + tuple(r for r in ended if r.sum_eur < 0))
    return Audit(
        run_date=today or date.today(),
        files=tuple(facts),
        missing=tuple(d for d in dialects.REGISTRY if d not in {f.dialect for f in facts}),
        ignored=tuple(ignored),
        duplicates=sum(f.rows for f in facts) - len(rows),
        overlaps=_overlaps(facts),
        paypal_spending=-sum((tx.amount_eur for tx in pool if is_paypal_funding(tx)), Decimal("0")),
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
                    else "no running pay, see Fixed" if pay_found and not recurring_income else "n/a"),
        margin=kpis.recurring_margin(recurring_income, fixed_costs),
        payees=payees,
        ended=ended,
    )
