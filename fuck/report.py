"""The terminal one-pager. A number that the audit cannot compute prints as n/a with its reason."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from fuck.audit import Audit
from fuck.detect import MIN_MONTHS
from fuck.normalize import NettingSummary

WIDTH = 72
STREAMS_SHOWN = 3  # The rest collapse into one "N more" line.
NAME_WIDTH = 15    # Width of an income stream name.
WORDS_AT = 32      # Column of the words beside a number.
REC = {"savings rate": "rec. min 10%, solid 15%, wealth 20%",
       "fixed-cost ratio": "rec. max 30%, ceiling 50%, critical 65%"}


def _ascii(text: str) -> str:
    """Transliterate to ASCII. A letter with no ASCII base drops out, so "ß" is mapped first."""
    return unicodedata.normalize("NFKD", text.replace("ß", "ss")).encode("ascii", "ignore").decode()


def payee(name: str) -> str:
    """Return the name to print. Some rows have none, such as interest from Trade Republic."""
    return _ascii(name) or "no name"


def _pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{(value * 100).quantize(Decimal('0.1'))}%"


def _eur(value: Decimal) -> str:
    return f"EUR {value.quantize(Decimal('0.01'))}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def months(audit: Audit) -> Decimal:
    return audit.months.quantize(Decimal("0.1"))


def too_short(span: Decimal) -> bool:
    """Say if a span of months is too short to find monthly payments. It rounds like the page."""
    return span.quantize(Decimal("0.1")) < MIN_MONTHS


def issues(audit: Audit) -> int:
    """Count what Logs lists and what may change the numbers."""
    return len(audit.netting.unmatched) + len(audit.overlaps)


def streams(audit: Audit) -> list[tuple[str, Decimal]]:
    """Return the income streams to show. The tail collapses into one "N more" row."""
    rows = [(payee(name)[:NAME_WIDTH], share) for name, share in audit.streams.items()]
    rest = rows[STREAMS_SHOWN:]
    more = [(f"{len(rest)} more", sum((share for _, share in rest), Decimal(0)))] if rest else []
    return rows[:STREAMS_SHOWN] + more


def ratio_income(audit: Audit) -> str:
    """Name the income behind the fixed-cost ratio, so a wrong one is easy to see."""
    return "" if audit.fixed_ratio is None else f"of {_eur(audit.monthly_income)} per month, {audit.income_basis}"


def margin(audit: Audit) -> tuple[str, str]:
    """Return the margin and its words."""
    if audit.margin is None:
        return "n/a", "no clear regular pay"
    return f"{audit.margin.quantize(Decimal('0.01'))}", "EUR per month, current prices"


def _netting_coverage(netting: NettingSummary) -> list[str]:
    lines = [
        f"   transfers: {plural(netting.pairs, 'pair')} ({netting.confirmed} confirmed by IBAN),"
        f" {plural(netting.one_leg, 'one-sided move')}",
        f"   transfers with the other account not in the files: {len(netting.unmatched)}",
    ]
    for tx in netting.unmatched:
        amount = _eur(tx.amount_eur) if tx.amount_eur is not None else "n/a"
        lines.append(
            f"     {tx.booked_date} {_ascii(tx.account):<20.20} {amount:>14} {_ascii(tx.payee_raw):.20}".rstrip()
        )
    return lines


def _coverage(audit: Audit) -> list[str]:
    read = {f.dialect for f in audit.files}
    lines = [f"   {plural(len(audit.files), 'file')}, {plural(audit.rows, 'row')}, {plural(len(read), 'format')}"]
    for f in audit.files:
        skipped = ", ".join(f"{reason} {n}" for reason, n in f.skipped.items())
        lines += [
            f"   {_ascii(f.name):.50} ({f.dialect})",
            f"     {_ascii(', '.join(f.accounts)):.40}, {f.first} to {f.last}"
            if f.first else "     no transactions",
            f"     {plural(f.rows, 'row')}, {sum(f.skipped.values())} skipped{':' * bool(skipped)}",
        ]
        if skipped:
            lines.append(f"       {skipped}")
        if f.no_eur:
            by_currency = ", ".join(f"{cur} {n}" for cur, n in f.no_eur.items())
            lines.append(f"     rows without EUR amount: {sum(f.no_eur.values())} ({by_currency})")
        lines += [f"     {note}" for note in f.notes]
    # Nothing shows which accounts a person has, so name a missing export only on proof.
    lines += ["   Only these files are counted. An account that you did not",
              "   export is absent from each number."]
    if audit.paypal_spending and "paypal" not in read:
        lines += ["   No PayPal export was given.",
                  f"      Bank debits to PayPal ({_eur(audit.paypal_spending)}) count as spending."]
    for before, after, paid in audit.paypal_gaps:
        lines += [f"   The PayPal files have no rows from {before} to {after}.",
                  f"      Bank debits to PayPal in that time ({_eur(paid)}) count as spending."]
    for name, paid in audit.unseen:
        lines += [f"   No {name} export was given.",
                  f"      Payments to {name} ({_eur(paid)}) count as spending."]
    if audit.ignored:
        lines += ["   The tool skipped these items, which are not exports:",
                  *(f"      {_ascii(n):.60}" for n in audit.ignored)]
    if audit.duplicates:
        lines.append(f"   {audit.duplicates} duplicates dropped")
    for a, b, start, end in audit.overlaps:
        lines += [f"   These files overlap, {start} to {end}, and may count twice:",
                  f"     {_ascii(a):.60}", f"     {_ascii(b):.60}"]
    if audit.paypal_spending and "paypal" in read:  # Otherwise the line above says it.
        lines.append(f"   bank debits to PayPal counted as spending: {_eur(audit.paypal_spending)}")
    return [*lines, *_netting_coverage(audit.netting), "   The tool reads no balances, so the emergency fund is n/a."]


def _fixed(audit: Audit) -> list[str]:
    lines = [f"   {'payee':<28} {'signal':<14} {'per month':>11} {'per year':>12}"]
    for r in audit.fixed:
        lines.append(f"   {payee(r.payee):<28.28} {r.signal:<14} {_eur(-r.monthly_eur):>11} {_eur(-r.annual_eur):>12}")
        if r.was_eur is not None:
            lines.append(f"     was {_eur(-r.was_eur)} per month")
    if not audit.fixed:
        lines.append("   none detected")
    if audit.ended:  # They stay out of ratio and margin, so the page must show them.
        lines += ["", "   Ended, not counted in ratio or margin",
                  f"   {'payee':<28} {'signal':<14} {'last paid':<10} {'per month':>13}",
                  *(f"   {payee(r.payee):<28.28} {r.signal:<14} {r.ended!s:<10} {_eur(r.monthly_eur):>13}"
                    for r in audit.ended)]
        # Both directions, so stopped costs never look like good news alone when pay stopped too.
        for label, sign in (("Stopped costs:", -1), ("Stopped pay:", 1)):
            ended = [sign * r.monthly_eur for r in audit.ended if sign * r.sum_eur > 0]
            if ended:
                per_month = sum(ended, Decimal(0))
                lines.append(f"   {label:<14} {_eur(per_month)} per month, {_eur(per_month * 12)} per year")
    lines.append("")
    if too_short(audit.months):
        lines += [f"   Finding monthly payments from their dates needs {MIN_MONTHS} or more months.",
                  f"   This page covers {months(audit)} months."]
    return [*lines, "   Per month is the median (middle value) of the last 3 payments.",
            "   Other fixed costs use the average per month.",
            "   The tool finds quarterly and yearly payments only as standing orders."]


def _payees(audit: Audit) -> list[str]:
    lines = [f"   {payee(name):<30.30} {_eur(eur):>14} {_pct(share):>7} {n:>9}"
             for name, eur, share, n in audit.payees]
    if not lines:
        return ["   none"]
    return [f"   {'payee':<30} {'spent':>14} {'share':>7} {'payments':>9}", *lines, "",
            "   Refunds reduce the amount spent.",
            "   This list leaves out fixed costs and transfers."]


def numbers(audit: Audit) -> list[str]:
    """Return section 2 as one table: label, value, words."""
    def row(label: str, value: str, words: str = "") -> str:
        return f"   {label:<19}{value:>8}  {words}".rstrip()

    def kpi(label: str, value: Decimal | None, band: str, note: str = "") -> list[str]:
        aid = [] if value is None else [note, REC[label]]
        return [row(label, _pct(value), band.replace("_", " ")), *(" " * WORDS_AT + a for a in aid if a)]

    lines = [*kpi("savings rate", audit.rate, audit.rate_band), ""]
    if too_short(audit.months):
        na = f"(needs {MIN_MONTHS} months)"
        lines += [row("fixed-cost ratio", "n/a", na), row("recurring margin", "n/a", na)]
    else:
        lines += [*kpi("fixed-cost ratio", audit.fixed_ratio, audit.fixed_band, ratio_income(audit)),
                  row("recurring margin", *margin(audit))]
        if audit.ended:
            lines.append(" " * WORDS_AT + f"{plural(len(audit.ended), 'ended contract')} left out, see Fixed")
    values = [(_pct(share), name) for name, share in streams(audit)] or [("n/a", "")]
    lines += ["", *(row("" if i else "income streams", *value) for i, value in enumerate(values))]
    lines += ["", row("emergency fund", "n/a", "no balances read. Aim for 3-12 months")]
    if n := issues(audit):
        lines[:0] = [f"   check              {plural(n, 'issue')} {'changes' if n == 1 else 'change'} these numbers, see Logs", ""]
    return lines


def render(audit: Audit) -> str:
    moves = [
        f"   {_ascii(route):<44.44} {_eur(amount):>14}"
        for route, amount in audit.netting.moves.items()
    ] or ["   none"]

    lines = [
        "=" * WIDTH,
        "F.U.C.K.: audit one-pager",
        f"Period {audit.first} to {audit.last} ({months(audit)} months), run {audit.run_date}",
        "=" * WIDTH,
        "",
        "1. Logs",
        *_coverage(audit),
        "",
        "2. The five numbers",
        *numbers(audit),
        "",
        "3. Moved between your accounts",
        *moves,
        "",
        "4. Fixed costs by annual cost",
        *_fixed(audit),
        "",
        "5. Largest variable payees",
        *_payees(audit),
        "",
    ]
    return "\n".join(lines)
