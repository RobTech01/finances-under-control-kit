"""Terminal one-pager along the review agenda.

Audit in, page out. This module formats only and does no arithmetic
beyond rounding.
A number that the audit cannot compute prints as n/a with its reason.
"""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from fuck.audit import Audit
from fuck.detect import MIN_MONTHS
from fuck.normalize import NettingSummary

WIDTH = 72
STREAMS_SHOWN = 3  # The rest collapse into one "N more" line.


def _ascii(text: str) -> str:
    """Transliterate so the page stays ASCII-only (umlauts lose their dots).

    NFKD cannot decompose "ß", so the code maps it to "ss" first.
    The code still drops other letters that NFKD cannot decompose.
    """
    text = text.replace("ß", "ss")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{(value * 100).quantize(Decimal('0.1'))}%"


def _eur(value: Decimal) -> str:
    return f"EUR {value.quantize(Decimal('0.01'))}"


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
    # The tool cannot know which accounts a person has.
    # So it states the limit once.
    # It names a missing export only when the files prove it.
    lines += ["   Only these files are counted. An account that you did not",
              "   export is absent from each number."]
    if audit.paypal_spending and "paypal" not in read:
        lines += ["   No PayPal export was given.",
                  f"      Bank debits to PayPal ({_eur(audit.paypal_spending)}) count as spending."]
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
        lines.append(f"   {_ascii(r.payee):<28.28} {r.signal:<14} {_eur(-r.monthly_eur):>11} {_eur(-r.annual_eur):>12}")
        if r.was_eur is not None:
            lines.append(f"     was {_eur(-r.was_eur)} per month")
    if not audit.fixed:
        lines.append("   none detected")
    if audit.ended:  # Ended rows stay out of ratio and margin, so show them. Dropping must not hide them.
        lines += ["", "   Ended, not counted in ratio or margin",
                  f"   {'payee':<28} {'signal':<14} {'last paid':<10} {'per month':>13}",
                  *(f"   {_ascii(r.payee):<28.28} {r.signal:<14} {r.ended!s:<10} {_eur(r.monthly_eur):>13}"
                    for r in audit.ended)]
        # Show what stopped in total, for both directions.
        # News on costs never stands alone when pay stopped too.
        for label, sign in (("Stopped costs:", -1), ("Stopped pay:", 1)):
            ended = [sign * r.monthly_eur for r in audit.ended if sign * r.sum_eur > 0]
            if ended:
                per_month = sum(ended, Decimal(0))
                lines.append(f"   {label:<14} {_eur(per_month)} per month, {_eur(per_month * 12)} per year")
    lines.append("")
    if (months := audit.months.quantize(Decimal("0.1"))) < MIN_MONTHS:
        lines += [f"   Finding monthly payments from their dates needs {MIN_MONTHS} or more months.",
                  f"   This page covers {months} months."]
    return [*lines, "   Per month is the median (middle value) of the last 3 payments.",
            "   Other fixed costs use the average per month.",
            "   The tool finds quarterly and yearly payments only as standing orders."]


def _payees(audit: Audit) -> list[str]:
    lines = [f"   {_ascii(name):<30.30} {_eur(eur):>14} {_pct(share):>7} {n:>9}"
             for name, eur, share, n in audit.payees]
    if not lines:
        return ["   none"]
    return [f"   {'payee':<30} {'spent':>14} {'share':>7} {'payments':>9}", *lines, "",
            "   Refunds reduce the amount spent.",
            "   This list leaves out fixed costs and transfers."]


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


REC = {"savings rate": "rec. min 10%, solid 15%, wealth 20%",
        "fixed-cost ratio": "rec. max 30%, ceiling 50%, critical 65%"}
NAME_WIDTH = 15  # Width of income stream names. view.py draws its share bars from BAR_AT.
BAR_AT = 48
VALUE_END, WORDS_AT = 30, 32


def numbers(audit: Audit, below=None, beside=None) -> list[str]:
    """Return section 2 as one table: label, value (ends column 30), words from column 32.

    Under each KPI row sits its reading aid.
    That aid is below(label), by default the recommendation as text.
    beside(share) returns a bar drawn at column BAR_AT next to an income
    stream row (view.py).
    The printed page passes neither.
    """
    short = audit.months.quantize(Decimal("0.1")) < MIN_MONTHS

    def row(label: str, value: str, words: str = "", extra: str = "") -> str:
        text = f"   {label:<{VALUE_END - 3 - 8}}{value:>8}  {words}"
        return f"{text:<{BAR_AT}}{extra}".rstrip() if extra else text.rstrip()

    def kpi(label: str, value: Decimal | None, band: str) -> list[str]:
        first = row(label, _pct(value), band.replace("_", " "))
        if value is None:
            return [first]
        return [first, below(label) if below else " " * WORDS_AT + REC[label]]

    lines = [*kpi("savings rate", audit.rate, audit.rate_band), ""]
    if short:
        na = f"(needs {MIN_MONTHS} months)"
        lines += [row("fixed-cost ratio", "n/a", na), row("recurring margin", "n/a", na)]
    else:
        lines += [*kpi("fixed-cost ratio", audit.fixed_ratio, audit.fixed_band),
                  row("recurring margin", f"{audit.margin.quantize(Decimal('0.01'))}", "EUR per month, current prices")]
        if audit.ended:
            lines.append(" " * WORDS_AT + f"{plural(len(audit.ended), 'ended contract')} left out, see Fixed")
    streams = [(_ascii(name)[:NAME_WIDTH], share) for name, share in audit.streams.items()]
    shown = streams[:STREAMS_SHOWN]
    if rest := streams[STREAMS_SHOWN:]:
        shown.append((f"{len(rest)} more", sum((share for _, share in rest), Decimal(0))))
    lines.append("")
    label = "income streams"
    for name, share in shown:
        lines.append(row(label, _pct(share), name, beside(share) if beside else ""))
        label = ""
    if not shown:
        lines.append(row(label, "n/a"))
    lines += ["", row("emergency fund", "n/a", "no balances read. Aim for 3-12 months")]
    if n := len(audit.netting.unmatched) + len(audit.overlaps):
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
        f"Period {audit.first} to {audit.last} ({audit.months.quantize(Decimal('0.1'))}"
        f" months), run {audit.run_date}",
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
