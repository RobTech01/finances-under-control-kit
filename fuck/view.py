"""The audit as a static, Mac-style window; html() is the only shell.

The page is a window in the Mac style.
It has a toolbar of facts, a sidebar of five tabs and a main pane.
The views switch with CSS :target alone.
The page holds no script, so its CSP allows styles and nothing else.
Numbers and Fixed come from the Audit through the formatters of report.
So every value reads as in the text report.
Variable is a table of the same rows.
Transfers and Logs are slices of report.render().
The code splits them on the numbered section headers.
So they cannot drift from the text report.
Print shows every panel.
"""

from __future__ import annotations

import html as _html
import re
from decimal import Decimal
from itertools import groupby

from fuck import report
from fuck.audit import Audit
from fuck.detect import MIN_MONTHS

_HEADER = re.compile(r"\d\. ")

MARKER = "\u25bc"  # The zone-bar marker.
UNDER, OVER = "<", ">"  # Overflow glyphs at the edge cell of a clamped zone bar.


def sections(page: str) -> tuple[list[str], dict[str, list[str]]]:
    """Split a rendered page into header lines and {section number: lines}."""
    header: list[str] = []
    slices: dict[str, list[str]] = {}
    current = header
    for line in page.split("\n"):
        if _HEADER.match(line):
            current = slices.setdefault(line[0], [])
        current.append(line)
    return header, slices


def zones(lo: Decimal, hi: Decimal, edges, codes: str, width: int) -> str:
    """Return one zone code per cell, from the midpoint of the cell against the band edges.

    The page colours the zones.
    """
    return "".join(codes[sum(lo + (hi - lo) * (i + Decimal("0.5")) / width >= e for e in edges)]
                   for i in range(width))


def zone_bar(value: Decimal, lo: Decimal, hi: Decimal, edges, codes: str, width: int) -> tuple[str, str]:
    """Return (marker row, zone codes), both width cells.

    The marker sits in the cell that holds the value.
    A value past either end shows an overflow glyph at the edge cell instead.
    """
    z = zones(lo, hi, edges, codes, width)
    if value < lo:
        return UNDER + " " * (width - 1), z
    if value > hi:
        return " " * (width - 1) + OVER, z
    at = min(int((value - lo) / (hi - lo) * width), width - 1)
    return " " * at + MARKER + " " * (width - 1 - at), z


BAR_WIDTH = 24
# Zones come from the band edges in fuck/kpis.py.
# Codes: r red, o orange, y yellow, l light green, g green.
SAVINGS_ZONES = (Decimal(0), Decimal("0.30"), (Decimal("0.10"), Decimal("0.15"), Decimal("0.20")), "rylg")
FIXED_ZONES = (Decimal(0), Decimal("0.80"), (Decimal("0.30"), Decimal("0.50"), Decimal("0.65")), "gyor")

TABS = ("Numbers", "Fixed", "Variable", "Transfers", "Logs")
RANKED, TOP_PAYEES = 8, 5  # Rows that the Numbers panel shows of the fixed and variable lists.
esc = _html.escape
# Value colour per band in fuck/kpis.py.
# At an edge, the marker cell can sit in the next zone.
# The band word cannot, so it sets the colour.
TONE = {"below_floor": "r", "floor": "y", "solid": "l", "wealth_building": "g",
        "comfortable": "g", "acceptable": "y", "over_ceiling": "o", "critical": "r"}


def _strip(value: Decimal, scale) -> str:
    """Band strip: CSS zone segments, the marker, edge labels."""
    lo, hi, edges, codes = scale
    marker, zone = zone_bar(value, lo, hi, edges, codes, BAR_WIDTH)
    at = next(i for i, c in enumerate(marker) if c != " ")
    segs = "".join(f'<i class="z{k}" style="flex:{len(list(g))}"></i>' for k, g in groupby(zone))
    ticks = "".join(f'<span style="left:{(e - lo) / (hi - lo) * 100:.1f}%">{int(e * 100)}%</span>' for e in edges)
    mark = f'<b class="mk" style="left:{(at + Decimal("0.5")) / BAR_WIDTH * 100:.2f}%">{esc(marker[at])}</b>'
    return f'<span class="strip">{mark}<span class="bar">{segs}</span><span class="ticks">{ticks}</span></span>'


def _tile(label: str, value: str, words: str = "", extra: str = "", zone: str = "") -> str:
    """Return one Numbers tile, with its label as a class.

    The inner markup has no divs, so a tile ends at its closing div.
    """
    return (f'<div class="tile {label.replace(" ", "-")}"><h3>{esc(label)}</h3><span class="val c{zone}">{esc(value)}</span>'
            f'<p>{esc(words)}</p>{extra}</div>')


def _kpi(label: str, value: Decimal | None, band: str, scale) -> str:
    words = band.replace("_", " ")
    if value is None:
        return _tile(label, "n/a", words)
    return _tile(label, report._pct(value), words, f'{_strip(value, scale)}<p class="rec">{report.REC[label]}</p>', TONE.get(band, ""))


def _streams(audit: Audit) -> str:
    """Return the income streams tile.

    The tail collapses into one "N more" row, as in the report.
    """
    streams = [(report._ascii(name)[:report.NAME_WIDTH], share) for name, share in audit.streams.items()]
    shown = streams[:report.STREAMS_SHOWN]
    if rest := streams[report.STREAMS_SHOWN:]:
        shown.append((f"{len(rest)} more", sum((share for _, share in rest), Decimal(0))))
    if not shown:
        return _tile("income streams", "n/a")
    rows = "".join(f'<li><b>{report._pct(share)}</b> {esc(name)}<i style="width:{share * 100:.1f}%"></i></li>'
                   for name, share in shown)
    return f'<div class="tile income-streams"><h3>income streams</h3><ul>{rows}</ul></div>'


def _table(head: tuple[str, ...], rows: list[tuple[str, ...]], bars: list[str] | None = None) -> str:
    """Return a table with right-aligned numeric columns.

    bars are share widths. The code draws them in the last cell.
    """
    cols = "".join(f"<th>{h}</th>" for h in head)
    body = "".join(
        "<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row)
        + (f'<td class="bc"><i class="share" style="width:{bars[i]}"></i></td>' if bars else "") + "</tr>"
        for i, row in enumerate(rows))
    bar_head = '<th class="bc"></th>' * bool(bars)  # own name: Python 3.10 cannot nest these quotes in an f-string
    return f"<table><tr>{cols}{bar_head}</tr>{body}</table>"


def _cents(values) -> Decimal:
    """Sum as printed.

    The code rounds each value to cents first, so a total adds up the column above it.
    """
    return sum((v.quantize(Decimal("0.01")) for v in values), Decimal(0))


def _fixed_total(audit: Audit) -> Decimal:
    return -_cents(r.monthly_eur for r in audit.fixed)


def _payee_rows(audit: Audit, limit: int | None = None) -> list[tuple[str, ...]]:
    return [(report._ascii(name)[:30], report._eur(eur), report._pct(share), str(n))
            for name, eur, share, n in audit.payees[:limit]]


def _numbers_panel(audit: Audit) -> str:
    short = audit.months.quantize(Decimal("0.1")) < MIN_MONTHS
    tiles = []
    if n := len(audit.netting.unmatched) + len(audit.overlaps):
        count = report.plural(n, "issue")  # Show the count alone. The details live in Logs, one tap away.
        tiles.append(f'<div class="tile check"><h3>check</h3><a class="val c" href="#logs">{count}</a></div>')
    tiles.append(_kpi("savings rate", audit.rate, audit.rate_band, SAVINGS_ZONES))
    if short:
        na = f"(needs {MIN_MONTHS} months)"
        tiles += [_tile("fixed-cost ratio", "n/a", na), _tile("recurring margin", "n/a", na)]
    else:
        tiles += [_kpi("fixed-cost ratio", audit.fixed_ratio, audit.fixed_band, FIXED_ZONES),
                  _tile("recurring margin", f"{audit.margin.quantize(Decimal('0.01'))}", "EUR per month, current prices",
                        f'<p>{report.plural(len(audit.ended), "ended contract")} left out, see Fixed</p>'
                        if audit.ended else "",
                        zone="r" if audit.margin < 0 else "")]  # A deficit reads red, like a failing KPI.
    tiles += [_streams(audit), _tile("emergency fund", "n/a", "no balances read. Aim for 3-12 months")]
    total = -_fixed_total(audit)
    ranked = audit.fixed[:RANKED]
    fixed = (_table(("payee", "per month"), [(report._ascii(r.payee)[:28], report._eur(-r.monthly_eur)) for r in ranked],
                    [f"{r.monthly_eur / total * 100:.1f}%" if total else "0%" for r in ranked])
             if ranked else "<p>none detected</p>")
    more = f"<p class=\"note\">{len(audit.fixed) - RANKED} more in Fixed.</p>" if len(audit.fixed) > RANKED else ""
    payees = _table(("payee", "spent", "share", "payments"), _payee_rows(audit, TOP_PAYEES)) if audit.payees else "<p>none</p>"
    return (f'<div class="tiles">{"".join(tiles)}</div>'
            f"<h2>Fixed costs by size</h2>{fixed}{more}<h2>Largest variable payees</h2>{payees}")


SIGNALS = ("standing order", "monthly")  # Fixed groups, in this order.


def _initial(payee: str) -> str:
    """Return the first letter or digit of the payee, for its circle.

    The page shows no logos and fetches nothing.
    """
    return next((c.upper() for c in report._ascii(payee) if c.isalnum()), "")


def _chip(r) -> str:
    """Return the change since the price before, signed, then its percent.

    A price of zero gives no percent.
    """
    if r.was_eur is None:
        return ""
    now, before = -r.monthly_eur, -r.was_eur
    pct = f", {'+' * (now > before)}{report._pct((now - before) / before)}" if before else ""
    return f'<span class="chip">{now - before:+.2f} since last price{pct}</span>'


def _fixed_panel(audit: Audit, notes: list[str], stopped: list[str]) -> str:
    """Return rows under one header per signal.

    Each row has an amount gutter, an initial, the payee and the signal.
    A row with a price change also has a chip.
    Each header counts its rows and sums their per year.
    So the headers add up to section 4.
    A row opens its detail pane with details and summary, so the page stays script-free.
    """
    total = _fixed_total(audit)

    def row(r) -> str:
        facts = [("signal", r.signal), ("per month", report._eur(-r.monthly_eur)), ("per year", report._eur(-r.annual_eur))]
        if r.was_eur is not None:
            facts.append(("price before", f"{report._eur(-r.was_eur)} per month"))
        facts.append(("share of fixed costs", report._pct(-r.monthly_eur / total if total else None)))
        return (f'<details><summary class="row"><span class="amt">{report._eur(-r.monthly_eur)}</span>'
                f'<i class="ini" aria-hidden="true">{esc(_initial(r.payee))}</i>'
                f'<span class="who">{esc(report._ascii(r.payee)[:28])}</span><span class="sig">{esc(r.signal)}</span>'
                + _chip(r) + '</summary><dl class="detail">'
                + "".join(f"<dt>{k}</dt><dd>{esc(v)}</dd>" for k, v in facts) + "</dl></details>")
    body = ""
    for signal in dict.fromkeys((*SIGNALS, *(r.signal for r in audit.fixed))):  # A signal that detect.py adds later still shows.
        if rows := [r for r in audit.fixed if r.signal == signal]:
            per_year = report._eur(-_cents(r.annual_eur for r in rows))
            body += (f'<h3 class="grp">{esc(signal.capitalize())}: <span>{report.plural(len(rows), "cost")}, '
                     f'{per_year} per year</span></h3>' + "".join(row(r) for r in rows))
    body = body or '<p class="row">none detected</p>'
    if audit.ended:  # Left out of the totals, so show them signed and dated. Dropping must not hide them.
        body += "<h2>Ended, not counted in ratio or margin</h2>" + "".join(
            f'<div class="row ended"><span class="amt">{report._eur(r.monthly_eur)}</span>'
            f'<i class="ini" aria-hidden="true">{esc(_initial(r.payee))}</i>'
            f'<span class="who">{esc(report._ascii(r.payee)[:28])}</span><span class="sig">{esc(r.signal)}</span>'
            f'<span class="was">last paid {r.ended}</span></div>' for r in audit.ended)
        body += "".join(f'<p class="total">{esc(t)}</p>' for t in stopped)  # These are the total lines of the report.
    return (f"<h2>Fixed costs: {report._eur(total)} per month</h2>{body}"
            + "".join(f'<p class="note">{esc(n)}</p>' for n in notes))


def _footnotes(slice_: list[str]) -> list[str]:
    """Return the lines that a report section prints below its rows, after the last blank line."""
    lines = "\n".join(slice_[1:]).rstrip().split("\n")
    return [l.strip() for l in lines[len(lines) - lines[::-1].index(""):]] if "" in lines else []


def _text_panel(lines: list[str]) -> str:
    return f"<pre>{esc(chr(10).join(lines[1:]))}</pre>"


_TOKENS = """\
:root { --bg: #fff; --side-top: #efeeeb; --side-bot: #ecebe8; --side-edge: #e4e3e1; --desk: #d9d9d9;
  --sel: rgba(0,0,0,.07); --pill: rgba(255,255,255,.92); --field: #f4f4f6;
  --t1: #1d1d1f; --t2: #3a3a3a; --t3: #6e6e6e; --t4: #6b6560; --line: #eaeaea; --nav: #5f8fd6;
  --red: #c9372c; --orange: #b35f00; --green: #1f8a3a; --blue: #007aff; --bar: #9db9e0; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #1f1f1f; --side-top: #2e2b29; --side-bot: #2a2826; --side-edge: #111; --desk: #111;
    --sel: rgba(255,255,255,.1); --pill: rgba(62,62,62,.92); --field: #2c2c2e;
    --t1: #ececec; --t2: #cfcfcf; --t3: #9a9a9a; --t4: #a09890; --line: #333; --nav: #6ea0ec;
    --red: #ff6b5f; --orange: #ffa53a; --green: #30d158; --blue: #0a84ff; --bar: #5a7aa8; }
}
"""
_STYLE = _TOKENS + """\
* { box-sizing: border-box; margin: 0; }
body { background: var(--desk); color: var(--t1); padding: 24px;
  font: 13px/1.35 -apple-system, "SF Pro Text", system-ui, sans-serif; font-variant-numeric: tabular-nums; }
.win { display: grid; grid-template-columns: 220px minmax(0, 1fr); grid-template-rows: 56px 1fr; max-width: 1100px;
  min-height: 560px; margin: 0 auto; background: var(--bg); border-radius: 12px; overflow: hidden;
  box-shadow: 0 0 0 .5px rgba(0,0,0,.2), 0 12px 40px rgba(0,0,0,.25); }
.side { grid-row: 1 / 3; position: relative; padding: 56px 10px 14px 12px; border-right: 1px solid var(--side-edge);
  background: linear-gradient(var(--side-top), var(--side-bot)); }
.lights { position: absolute; left: 19px; top: 21px; display: flex; gap: 9px; }
.lights i { width: 14px; height: 14px; border-radius: 50%; background: var(--c); }
.side a { display: block; margin: 3px 0; padding: 6px 9px; border-radius: 8px; font-size: 14px; color: var(--t1); text-decoration: none; }
body:not(:has(.pane > section:target)) a[href="#numbers"],
""" + ",\n".join(f'body:has(#{t.lower()}:target) a[href="#{t.lower()}"]' for t in TABS[1:]) + """ { background: var(--sel); font-weight: 600; }
.side a:focus-visible { outline: 2px solid var(--blue); }
.side .sub { display: flex; justify-content: space-between; margin: -2px 0 3px 14px; padding: 3px 9px; font-size: 12.5px; color: var(--t3); }
.side .sub b { font-weight: 500; }
.tb { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; padding: 0 20px 0 16px; }
.pill { padding: 8px 14px; border-radius: 20px; background: var(--pill); font-size: 14px; font-weight: 500; white-space: nowrap;
  box-shadow: 0 0 0 .5px rgba(0,0,0,.05), 0 1px 4px rgba(0,0,0,.09); }
.pill span, .run { color: var(--t3); font-weight: 400; }
.run { margin-left: auto; }
.pane { padding: 4px 20px 24px; min-width: 0; }
.pane > section { display: none; scroll-margin-top: 400px; }  /* a followed link keeps the window top in view */
body:not(:has(.pane > section:target)) #numbers, .pane > section:target { display: block; }
h1, h2 { color: var(--t1); letter-spacing: -.2px; }
h2 { margin: 22px 0 8px; padding-bottom: 6px; font-size: 13px; font-weight: 600; border-bottom: 1px solid var(--line); }
h1 { margin: 10px 0 4px; font-size: 22px; font-weight: 600; }
.note, .rec, th, .sig, .was { color: var(--t3); }
.privacy { margin: 0 20px 4px; color: var(--t4); font-size: 12px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 18px 20px; margin-top: 10px; }
.tile { min-width: 0; }
.tile h3 { padding-bottom: 6px; border-bottom: 1px solid var(--line); font-size: 13px; font-weight: 600; }
.tile h3::first-letter { text-transform: uppercase; }
.tile p { margin-top: 2px; color: var(--t2); } .tile .val { display: block; margin-top: 14px; font-size: 26px; font-weight: 600; }
.tile .rec { font-size: 12px; color: var(--t3); }
.tile.check { position: relative; } .tile.check a { color: var(--orange); text-decoration: none; }
.tile.check a::before { content: ""; position: absolute; inset: 0; }  /* the whole tile is the link */
.tile.check a::after { content: " \\203A"; color: var(--t3); }
.cr { color: var(--red); } .co, .cy { color: var(--orange); } .cl, .cg { color: var(--green); }
.tile ul { margin: 12px 0 0; padding: 0; list-style: none; }
.tile li { position: relative; padding: 3px 0 7px; }
.tile li i { position: absolute; left: 0; bottom: 1px; height: 3px; border-radius: 2px; background: var(--bar); }
.strip { position: relative; display: block; margin: 20px 0 22px; }
.bar { display: flex; height: 8px; border-radius: 4px; overflow: hidden; }
.bar i { display: block; }
.zr { background: #f2b8b0; } .zo { background: #f6cf9e; } .zy { background: #f3e39c; } .zl { background: #cbe6b4; } .zg { background: #a6d596; }
.bar i { print-color-adjust: exact; -webkit-print-color-adjust: exact; }
.mk { position: absolute; top: -15px; width: 1em; margin-left: -.5em; text-align: center; font-size: 11px; line-height: 1; color: var(--t1); }
.ticks { position: relative; display: block; height: 14px; margin-top: 3px; font-size: 11px; color: var(--t3); }
.ticks span { position: absolute; margin-left: -1.2em; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 6px 8px 6px 0; text-align: left; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
th { font-weight: 400; font-size: 12px; }
td:nth-child(n+2), th:nth-child(n+2) { text-align: right; white-space: nowrap; }
td.bc { width: 35%; padding-right: 0; text-align: left; }
td .share { display: block; height: 6px; border-radius: 3px; background: var(--bar); }
.row { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 13.5px; }
.amt { width: 9em; text-align: right; color: var(--t2); font-weight: 500; }
.ini { width: 22px; height: 22px; border-radius: 50%; background: var(--bar); flex: none; color: var(--t1);
  font: 600 12px/22px -apple-system, system-ui, sans-serif; text-align: center; print-color-adjust: exact; -webkit-print-color-adjust: exact; }
.ended .ini { background: none; color: var(--t3); box-shadow: inset 0 0 0 1.5px var(--t3); }  /* hollow: not counted */
summary.row { cursor: pointer; list-style: none; } summary.row::-webkit-details-marker { display: none; }
summary.row:focus-visible { outline: 2px solid var(--blue); }
.chip { padding: 1px 8px; border-radius: 10px; font-size: 12px; color: var(--orange);
  background: color-mix(in srgb, var(--orange) 12%, transparent); }
.detail { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; margin: 0; padding: 10px 0 12px calc(9em + 38px);
  border-bottom: 1px solid var(--line); font-size: 12.5px; }
.detail dt { color: var(--t3); } .detail dd { margin: 0; }
h3.grp { margin: 16px 0 0; font-size: 12px; font-weight: 600; color: var(--t2); }
h3.grp span { font-weight: 400; color: var(--t3); }
.who { font-weight: 600; } .sig, .was { font-size: 12.5px; }
.note { margin-top: 10px; font-size: 12px; }
.total { margin-top: 8px; font-size: 13px; font-weight: 600; white-space: pre-wrap; }  /* keeps the report's column spaces */
pre { overflow-x: auto; margin-top: 12px; font: 12px/1.4 ui-monospace, "SF Mono", Menlo, monospace; }
@media (max-width: 700px) {  /* phone: the three KPIs as large numbers, issues on top, the rest in its own tab */
  body { padding: 0; background: var(--bg); } .win { display: block; border-radius: 0; box-shadow: none; min-height: 0; }
  .lights, .privacy, .rec, .run, .tb .pill:first-child, #numbers h1, #numbers h2, #numbers table, #numbers .note,
  .tile.emergency-fund, .tile.income-streams i, .bc, .side .sub { display: none; }
  .side { padding: 8px 12px 0; border-right: 0; background: var(--bg); } .side nav { display: flex; gap: 0 2px; }
  /* a finger needs 44px; the five tabs share a 320px row, so none sits off-screen */
  .side nav a { flex: 1 0 auto; min-height: 44px; box-sizing: border-box; margin: 0; padding: 13px 4px; font-size: 13px; text-align: center; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; }  /* a cut-off log line hides the reason it reports */
  .tb { padding: 4px 12px 0; border: 0; background: none; }
  .tb .pill { padding: 0; border: 0; box-shadow: none; background: none; font-size: 12px; color: var(--t3); white-space: normal; }
  .pane { padding: 4px 12px 20px; } .amt { width: auto; text-align: left; } .detail { padding-left: 0; } td, th { white-space: normal !important; padding-right: 6px; }
  .tiles { display: flex; flex-direction: column; gap: 22px; margin-top: 14px; }
  .tile h3 { padding: 0; margin: 0; border: 0; font-size: 13px; font-weight: 500; color: var(--t2); }
  .tile .val { margin: 2px 0 0; font-size: 40px; line-height: 1.1; } .tile .strip { margin: 18px 0 4px; }
  .tile.check { display: grid; grid-template-columns: 28px 1fr; column-gap: 10px; align-items: center; margin-bottom: 4px;
    padding: 10px 12px; border-radius: 10px; background: color-mix(in srgb, var(--orange) 14%, transparent); }
  .tile.check h3 { display: none; }
  .tile.check::before { content: "!"; width: 28px; height: 28px; border-radius: 50%; background: var(--orange);
    color: #fff; font: 700 17px/28px -apple-system, system-ui, sans-serif; text-align: center; }
  .tile.check .val { margin: 0; font-size: 15px; color: var(--t1); }
}
@media print { .pane > section { display: block !important; } .side { display: none; }
  body, .win { background: #fff; padding: 0; box-shadow: none; }
  .win { display: block; overflow: visible; }  /* Chrome prints an overflow-hidden grid as one clipped page */
  details::details-content { content-visibility: visible; display: block; } }  /* a closed pane prints open where supported */
"""

# The page fetches nothing and runs nothing. It holds styles only.
_CSP = "default-src 'none'; style-src 'unsafe-inline'"


def html(audit: Audit) -> str:
    """Return the audit as one self-contained window page.

    The output is deterministic, with no clock and no script.
    """
    page = report.render(audit)
    slices = sections(page)[1]
    notes = _footnotes(slices["4"])
    panels = [
        ("Numbers", _numbers_panel(audit)),
        ("Fixed", _fixed_panel(audit, notes, [l.strip() for l in slices["4"] if l.startswith("   Stopped ")])),
        ("Variable", (_table(("payee", "spent", "share", "payments"), _payee_rows(audit)) if audit.payees else "<p>none</p>")
         + "".join(f'<p class="note">{esc(n)}</p>' for n in _footnotes(slices["5"]))),
        ("Transfers", _text_panel(slices["3"])),
        ("Logs", _text_panel(slices["1"])),
    ]
    period = f"{audit.first} to {audit.last}" if audit.first else "no transactions"
    facts = [f"{report.plural(len(audit.files), 'file')} <span>{report.plural(audit.rows, 'row')}</span>",
             f"{period} <span>{audit.months.quantize(Decimal('0.1'))} months</span>"]
    # Ended groups are out of the totals, so the sidebar gives their count and no amount.
    # It uses a span, not a link.
    # :target switches whole sections, and the Fixed link already opens the ended rows.
    ended = f'<span class="sub">Ended <b>{len(audit.ended)}</b></span>' if audit.ended else ""
    nav = "".join(f'<a href="#{t.lower()}">{t}</a>' + (ended if t == "Fixed" else "") for t in TABS)
    sections_html = "\n".join(f'<section id="{t.lower()}"><h1>{t}</h1>{body}</section>' for t, body in panels)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>F.U.C.K. report</title>
<style>
{_STYLE}</style>
</head>
<body>
<div class="win">
<aside class="side"><span class="lights" aria-hidden="true"><i style="--c:#ff5f57"></i><i style="--c:#febc2e"></i><i style="--c:#28c840"></i></span>
<nav aria-label="Report sections">{nav}</nav></aside>
<header class="tb">{"".join(f'<span class="pill">{f}</span>' for f in facts)}<span class="run">Run {audit.run_date}</span></header>
<main class="pane">
<p class="privacy">This file holds bank data. Keep it private. Delete it when you are done.</p>
{sections_html}
</main>
</div>
</body>
</html>
"""
