"""Terminal one-pager along the review agenda.

Audit in, page out: formatting only, no arithmetic beyond rounding.
A number the audit cannot compute prints as n/a with its reason.
"""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from fuck.audit import Audit
from fuck.detect import MIN_MONTHS
from fuck.normalize import NettingSummary

WIDTH = 72
STREAMS_SHOWN = 3  # the rest collapse into one "N more" line


def _ascii(text: str) -> str:
    """Transliterate so the page stays ASCII-only (umlauts lose their dots).

    NFKD cannot decompose "ß", so it is mapped to "ss" first; other
    non-decomposable letters are still dropped.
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
        f" {plural(netting.one_leg, 'one-leg move')}",
        f"   unmatched transfer candidates: {len(netting.unmatched)}",
    ]
    for tx in netting.unmatched:
        amount = _eur(tx.amount_eur) if tx.amount_eur is not None else "n/a"
        lines.append(
            f"     {tx.booked_date} {_ascii(tx.account):<20.20} {amount:>14} {_ascii(tx.payee_raw):.20}".rstrip()
        )
    return lines


def _coverage(audit: Audit) -> list[str]:
    sources = len({f.dialect for f in audit.files})
    lines = [f"   {plural(len(audit.files), 'file')}, {plural(audit.rows, 'row')},"
             f" {sources} of {sources + len(audit.missing)} sources"]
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
        if not f.checked:
            lines.append("     not yet checked on a real file")
    for name in audit.missing:
        consequence = (f"bank debits to PayPal ({_eur(audit.paypal_spending)}) count as spending"
                       if name == "paypal" and audit.paypal_spending else "its spending and income are absent")
        lines += [f"   NOT PROVIDED  {name}:", f"      {consequence}"]
    if audit.ignored:
        lines += ["   not read (folder holds other files):", *(f"      {_ascii(n):.60}" for n in audit.ignored)]
    if audit.duplicates:
        lines.append(f"   {audit.duplicates} duplicates dropped")
    for a, b, start, end in audit.overlaps:
        lines += [f"   possible double counting, {start} to {end}:",
                  f"     {_ascii(a):.60}", f"     {_ascii(b):.60}"]
    if audit.paypal_spending and "paypal" not in audit.missing:  # else the NOT PROVIDED line says it
        lines.append(f"   bank debits to PayPal counted as spending: {_eur(audit.paypal_spending)}")
    return [*lines, *_netting_coverage(audit.netting), "   balances not read: emergency fund n/a"]


def _fixed(audit: Audit) -> list[str]:
    lines = [f"   {'payee':<28} {'signal':<14} {'per month':>11} {'per year':>12}"]
    for r in audit.fixed:
        lines.append(f"   {_ascii(r.payee):<28.28} {r.signal:<14} {_eur(-r.monthly_eur):>11} {_eur(-r.annual_eur):>12}")
        if r.was_eur is not None:
            lines.append(f"     was {_eur(-r.was_eur)} per month")
    if not audit.fixed:
        lines.append("   none detected")
    if audit.ended:  # out of ratio and margin, so shown: dropping must not hide
        lines += ["", "   Ended, not counted in ratio or margin",
                  f"   {'payee':<28} {'signal':<14} {'last paid':<10} {'per month':>13}",
                  *(f"   {_ascii(r.payee):<28.28} {r.signal:<14} {r.ended!s:<10} {_eur(r.monthly_eur):>13}"
                    for r in audit.ended)]
        # What stopped, in total, for both directions: news on costs never
        # stands alone when pay stopped too.
        for label, sign in (("Stopped costs:", -1), ("Stopped pay:", 1)):
            ended = [sign * r.monthly_eur for r in audit.ended if sign * r.sum_eur > 0]
            if ended:
                per_month = sum(ended, Decimal(0))
                lines.append(f"   {label:<14} {_eur(per_month)} per month, {_eur(per_month * 12)} per year")
    lines.append("")
    if (months := audit.months.quantize(Decimal("0.1"))) < MIN_MONTHS:
        lines.append(f"   Recurrence by interval needs {MIN_MONTHS} or more months;"
                     f" this page covers {months}.")
    return [*lines, "   Per month is the median of the last 3 payments, else the average.",
            "   Quarterly and yearly payments are found only as standing orders."]


def _payees(audit: Audit) -> list[str]:
    lines = [f"   {_ascii(name):<30.30} {_eur(eur):>14} {_pct(share):>7} {n:>9}"
             for name, eur, share, n in audit.payees]
    if not lines:
        return ["   none"]
    return [f"   {'payee':<30} {'spent':>14} {'share':>7} {'payments':>9}", *lines, "",
            "   Refunds are netted; fixed costs and transfers are left out."]


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


REC = {"savings rate": "rec. min 10%, solid 15%, wealth 20%",
        "fixed-cost ratio": "rec. max 30%, ceiling 50%, critical 65%"}
NAME_WIDTH = 15  # income stream names; view.py draws its share bars from BAR_AT
BAR_AT = 48
VALUE_END, WORDS_AT = 30, 32


def numbers(audit: Audit, below=None, beside=None) -> list[str]:
    """Section 2 as one table: label, value (ends column 30), words from column 32.

    Under each KPI row sits its reading aid: below(label), by default the
    recommendation as text. beside(share) returns a bar drawn at column BAR_AT
    next to an income stream row (view.py); the printed page passes neither.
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
    lines += ["", row("emergency fund", "n/a", "balances not read; aim 3-12 months")]
    if n := len(audit.netting.unmatched) + len(audit.overlaps):
        lines[:0] = [f"   check              {plural(n, 'issue')} {'moves' if n == 1 else 'move'} these numbers, see Logs", ""]
    return lines


def render(audit: Audit) -> str:
    moves = [
        f"   {_ascii(route):<44.44} {_eur(amount):>14}"
        for route, amount in audit.netting.moves.items()
    ] or ["   none"]

    lines = [
        "=" * WIDTH,
        "F.U.C.K. -- audit one-pager",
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
