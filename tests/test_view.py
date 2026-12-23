"""View core over the synthetic fixtures: section slices, band strips, the window page."""

import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from html import escape, unescape
from pathlib import Path

import pytest

from fuck import kpis, report, view
from fuck.audit import audit

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def fixtures_audit():
    return audit([FIXTURES], today=date(2026, 10, 4))


def test_header_and_slices_join_back_to_the_page(fixtures_audit):
    header, slices = view.sections(report.render(fixtures_audit))
    assert list(slices) == ["1", "2", "3", "4", "5"]
    assert "\n".join([*header, *(l for s in slices.values() for l in s)]) == report.render(fixtures_audit)
    assert slices["4"][0] == "4. Fixed costs by annual cost"


D = Decimal


@pytest.mark.parametrize("value", [D("-1.5"), D("-0.342"), D(0), D("0.30"), D("2.0")])
def test_zone_bar_is_exactly_width_cells(value):
    for scale in (view.SAVINGS_ZONES, view.FIXED_ZONES):
        marker, zones = view.zone_bar(value, *scale, 24)
        assert len(marker) == len(zones) == 24


def test_zone_bar_zones_follow_the_kpi_band_edges():
    assert view.zone_bar(D("0.166"), *view.FIXED_ZONES, 24)[1] == "g" * 9 + "y" * 6 + "o" * 4 + "r" * 5
    assert view.zone_bar(D("0.12"), *view.SAVINGS_ZONES, 24)[1] == "r" * 8 + "y" * 4 + "l" * 4 + "g" * 8


def test_zone_bar_marks_the_cell_that_holds_the_value():
    assert view.zone_bar(D("0.166"), *view.FIXED_ZONES, 24)[0] == " " * 4 + "\u25bc" + " " * 19
    assert view.zone_bar(D("0.12"), *view.SAVINGS_ZONES, 24)[0] == " " * 9 + "\u25bc" + " " * 14
    assert view.zone_bar(D("0.80"), *view.FIXED_ZONES, 24)[0] == " " * 23 + "\u25bc"


def test_zone_bar_clamps_with_an_overflow_glyph_at_the_edge_cell():
    assert view.zone_bar(D("-0.342"), *view.SAVINGS_ZONES, 24)[0] == "<" + " " * 23
    assert view.zone_bar(D("2.0"), *view.FIXED_ZONES, 24)[0] == " " * 23 + ">"


GOLDEN_HTML = Path(__file__).parent / "golden" / "fixtures_view.html"


def test_html_matches_the_golden_file(fixtures_audit):
    assert view.html(fixtures_audit) == GOLDEN_HTML.read_text(encoding="utf-8")


def _text(fragment: str) -> str:
    """Visible text of an HTML fragment: tags become spaces, entities decode, spaces collapse."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _panel(page: str, tab: str) -> str:
    return re.search(rf'<section id="{tab}".*?</section>', page, re.S).group(0)


def test_html_is_a_window_with_one_radio_one_label_and_one_panel_per_tab(fixtures_audit):
    style, page = view.html(fixtures_audit).split("</style>")
    nav = page[page.index("<nav"):page.index("</nav>")]  # panels may hold a label too (issues to Logs)
    for tab in ("numbers", "fixed", "variable", "transfers", "logs"):
        assert nav.count(f'for="tab-{tab}"') == 1 and page.count(f'<section id="{tab}"') == 1
        assert page.count(f'<input type="radio" name="tab" id="tab-{tab}"') == 1
        assert f"#tab-{tab}:checked ~ .pane > #{tab}" in style
    assert [t.lower() for t in view.TABS] == ["numbers", "fixed", "variable", "transfers", "logs"]
    assert re.findall(r"<label [^>]*>(.*?)</label>", nav) == list(view.TABS)  # in order; sub-rows are spans
    assert re.findall(r'id="([a-z-]+)" checked>', page) == ["tab-numbers"]
    assert page.index("<input") < page.index("<aside")  # The selector ~ reaches later siblings only.


def test_sidebar_counts_ended_groups_under_fixed_without_an_amount(fixtures_audit):
    """Ended groups leave the totals, so the sidebar gives their count only, right under Fixed."""
    def nav(a):
        page = view.html(a).split("</style>")[1]
        return page[page.index("<nav"):page.index("</nav>")]
    n = len(fixtures_audit.ended)
    assert n > 0
    side = nav(fixtures_audit)
    assert _text(side).startswith(f"Numbers Fixed Ended {n} Variable") and "EUR" not in side
    assert 'for="tab-ended"' not in side  # The count is no tab. Fixed holds the ended rows.
    assert "Ended" not in nav(replace(fixtures_audit, ended=()))


def test_html_has_no_script_and_the_exact_csp(fixtures_audit):
    page = view.html(fixtures_audit)
    assert "<script" not in page and "onclick" not in page
    assert '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">' in page


def test_html_needs_no_address_to_switch_tabs_and_prints_every_panel(fixtures_audit):
    """The phone page draws the same markup in its own document, where a #link would change the address."""
    page = view.html(fixtures_audit)
    assert ":target" not in page and "href=" not in page
    assert "@media print" in page and "prefers-color-scheme: dark" in page
    assert "max-width: 700px" in page and "holds bank data" in page
    assert " hidden" not in page.split("</style>")[1]  # no panel is hidden in the markup


def test_the_style_also_works_inside_a_shadow_root(fixtures_audit):
    """A shadow root has no :root and no body, so the colours and the font sit on :host and .win."""
    style = view.html(fixtures_audit).split("<style>")[1].split("</style>")[0]
    assert style.count(":root, :host {") == 2 and style.count(":root") == 2
    assert "font: 13px" not in re.search(r"^body \{.*?\}", style, re.S | re.M).group(0)


def test_html_is_self_contained_and_small(fixtures_audit):
    page = view.html(fixtures_audit)
    assert "http:" not in page and "https:" not in page and "//" not in page and "src=" not in page and "@import" not in page
    assert len(page.encode("utf-8")) < 300_000


def test_toolbar_shows_facts_only(fixtures_audit):
    page = view.html(fixtures_audit)
    bar = _text(page[page.index('<header'):page.index("</header>")])
    a = fixtures_audit
    for fact in (report.plural(len(a.files), "file"), report.plural(a.rows, "row"), f"{a.first} to {a.last}",
                 f"{a.months.quantize(D('0.1'))} months", f"Run {a.run_date}"):
        assert fact in bar, fact
    assert "<button" not in page and "<input" not in page[page.index("<header"):]


def _report_rows(audit):
    """(label, text after the value column) per non-blank line of report section 2, label carried down."""
    label = ""
    for line in report.numbers(audit):
        if line.strip():
            label = line[3:22].strip() or label
            yield label, " ".join(line[22:].split())


def _tiles(panel: str) -> dict[str, str]:
    return {m.group(1): _text(m.group(0)) for m in re.finditer(r'<div class="tile[^"]*"><h3>(.*?)</h3>.*?</div>', panel, re.S)}


def _variants(a):
    return {
        "fixtures": a,
        "no check line": replace(a, overlaps=(), netting=replace(a.netting, unmatched=[])),
        "one issue": replace(a, overlaps=(), netting=replace(a.netting, unmatched=a.netting.unmatched[:1])),
        "none rate": replace(a, rate=None, rate_band="n/a", streams={}),
        "two streams": replace(a, streams=dict(list(a.streams.items())[:2])),
        "short months": replace(a, months=D(1)),
        "off-scale": replace(a, rate=D("-1.5"), fixed_ratio=D("2.0")),
        "wealth": replace(a, rate=D("0.25"), rate_band="wealth_building", fixed_band="over_ceiling"),
        "no running pay": replace(a, fixed=(), fixed_ratio=None, fixed_band="no running pay, see Fixed"),
        "no payees": replace(a, payees=()),
        "regular pay": replace(a, income_basis="regular pay", margin=D("-12.30")),
    }


@pytest.mark.parametrize("name", ["fixtures", "no check line", "one issue", "none rate", "two streams",
                                  "short months", "off-scale", "wealth", "no running pay", "no payees", "regular pay"])
def test_numbers_panel_shows_every_section_2_value_next_to_its_own_label(fixtures_audit, name):
    a = _variants(fixtures_audit)[name]
    tiles = _tiles(_panel(view.html(a), "numbers"))
    rows = list(_report_rows(a))
    assert rows
    for label, rest in rows:
        if label == "check":  # the page shows the count only; the tile links to Logs, where the report's words point
            rest = re.match(r"\d+ issues?", rest).group(0)
        assert label in tiles, (label, list(tiles))
        assert rest in tiles[label], (label, rest, tiles[label])
    assert sorted(tiles) == sorted({label for label, _ in rows})


@pytest.mark.parametrize("name, count", [("fixtures", "3 issues"), ("one issue", "1 issue")])
def test_issues_tile_is_the_count_alone_and_opens_logs(fixtures_audit, name, count):
    """'3 issues' speaks for itself: no words under it, a tap goes to the Logs tab."""
    panel = _panel(view.html(_variants(fixtures_audit)[name]), "numbers")
    tile = re.search(r'<div class="tile check">.*?</div>', panel, re.S).group(0)
    assert _text(tile) == f"check {count}"
    assert f'<label class="val c" for="tab-logs">{count}</label>' in tile


def test_numbers_panel_collapses_streams_like_the_report(fixtures_audit):
    tile = _tiles(_panel(view.html(fixtures_audit), "numbers"))["income streams"]
    assert "0.5% 2 more" in tile and "85.5% arbeitgeber ag" in tile


def test_numbers_panel_draws_a_band_strip_per_band_kpi_with_labelled_edges(fixtures_audit):
    panel = _panel(view.html(fixtures_audit), "numbers")
    assert panel.count('<span class="strip"') == 2
    for edge in ("10%", "15%", "20%", "30%", "50%", "65%"):
        assert f">{edge}</span>" in panel
    assert panel.count('class="mk"') == 2
    assert "n/a" in _panel(view.html(replace(fixtures_audit, months=D(1))), "numbers")
    assert _panel(view.html(replace(fixtures_audit, months=D(1))), "numbers").count('<span class="strip"') == 1


def test_the_income_behind_the_ratio_shows_on_the_phone(fixtures_audit):
    """The phone layout hides .rec, so this line is no part of it."""
    tile = re.search(r'<div class="tile fixed-cost-ratio">.*?</div>', view.html(fixtures_audit), re.S).group(0)
    assert re.search(r"<p>of EUR [\d.]+ per month, all income</p>", tile)


@pytest.mark.parametrize("margin, cls", [(D("-401.84"), "val cr"), (D("0"), "val c"), (D("120.50"), "val c")])
def test_a_negative_margin_reads_red_like_a_failing_kpi(fixtures_audit, margin, cls):
    """A deficit gets the red tone, so the page never reads better than the numbers."""
    panel = _panel(view.html(replace(fixtures_audit, margin=margin)), "numbers")
    assert f'<span class="{cls}">{margin.quantize(D("0.01"))}</span>' in panel


@pytest.mark.parametrize("rate, ratio", [(D("0.10"), D("0.50")), (D("0.15"), D("0.6334")), (D("0.20"), D("0.64")),
                                         (D("0.0999"), D("0.30")), (D("0.25"), D("0.651"))])
def test_tile_colour_follows_the_band_word_not_the_marker_cell(fixtures_audit, rate, ratio):
    """At a band edge the marker cell can sit in the next zone; the value's colour must match its band word."""
    a = replace(fixtures_audit, rate=rate, rate_band=kpis.savings_rate_band(rate),
                fixed_ratio=ratio, fixed_band=kpis.fixed_cost_band(ratio))
    tiles = _panel(view.html(a), "numbers")
    for value, band in ((rate, a.rate_band), (ratio, a.fixed_band)):
        assert f'<span class="val c{view.TONE[band]}">{report._pct(value)}</span>' in tiles, (value, band)


def test_each_tile_carries_its_label_as_a_class_for_the_phone_layout(fixtures_audit):
    """The phone CSS picks tiles by name (issues on top, emergency fund hidden), never by position."""
    panel = _panel(view.html(fixtures_audit), "numbers")
    found = re.findall(r'<div class="tile ([a-z-]+)"><h3>(.*?)</h3>', panel)
    assert [label.replace(" ", "-") for _, label in found] == [cls for cls, _ in found]
    assert [cls for cls, _ in found][:4] == ["check", "savings-rate", "fixed-cost-ratio", "recurring-margin"]


def test_phone_layout_hides_only_what_another_tab_or_the_desktop_shows(fixtures_audit):
    """Below 700px: no window frame, no Numbers tables, no rec. lines, no empty emergency fund tile, no Ended sub-row."""
    page = view.html(fixtures_audit)
    phone = page[page.index("@media (max-width: 700px)"):page.index("@media print")]
    for rule in ("#numbers h1", "#numbers h2", "#numbers table", ".rec", ".tile.emergency-fund", ".tile.check::before",
                 ".side .sub"):
        assert rule in phone, rule


def test_zero_fixed_costs_do_not_break_the_share_bars(fixtures_audit):
    a = replace(fixtures_audit, fixed=(replace(fixtures_audit.fixed[0], monthly_eur=D(0)),))
    assert "EUR 0.00" in _text(_panel(view.html(a), "numbers"))


def test_tables_have_one_header_cell_per_column(fixtures_audit):
    for table in re.findall(r"<table>.*?</table>", view.html(fixtures_audit), re.S):
        head, *rows = re.findall(r"<tr>(.*?)</tr>", table, re.S)
        for row in rows:
            assert head.count("<th") == row.count("<td"), table[:120]


def test_band_strip_marks_an_overflowing_value_at_its_edge_cell(fixtures_audit):
    """A value past either scale end shows the overflow glyph at that end, not a clipped marker."""
    page = view.html(replace(fixtures_audit, rate=D("-1.5"), fixed_ratio=D("2.0")))
    assert '<b class="mk" style="left:2.08%">&lt;</b>' in page
    assert '<b class="mk" style="left:97.92%">&gt;</b>' in page


def test_report_renders_once_per_page(fixtures_audit, monkeypatch):
    calls = []
    real = report.render
    monkeypatch.setattr(report, "render", lambda a: calls.append(a) or real(a))
    view.html(fixtures_audit)
    assert len(calls) == 1


def test_numbers_panel_ranks_fixed_costs_and_lists_the_largest_variable_payees(fixtures_audit):
    panel = _panel(view.html(fixtures_audit), "numbers")
    text = _text(panel)
    first = fixtures_audit.fixed[0]
    assert f"{report._ascii(first.payee)[:28]} {report._eur(-first.monthly_eur)}" in text
    assert "<table" in panel and 'style="width:' in panel
    name, eur, share, n = fixtures_audit.payees[0]
    assert f"{report._ascii(name)[:30]} {report._eur(eur)} {report._pct(share)} {n}" in text


def _section_4_rows(audit):
    """(payee, signal, per month, per year, was) per fixed cost, read from report section 4."""
    out = []
    for line in view.sections(report.render(audit))[1]["4"][2:]:
        if line.startswith("   Ended"):
            break
        if line.startswith("     was "):
            out[-1] = (*out[-1][:4], line.strip()[4:].removesuffix(" per month"))
        elif line.startswith("   ") and not line.startswith("   none") and line.strip() and " EUR " in line:
            m = re.match(r"   (.{1,28}?)\s+(standing order|monthly)\s+(EUR \S+)\s+(EUR \S+)", line)
            out.append((*m.groups(), None))
    return out


def _fixed_rows(panel: str) -> dict[str, str]:
    """Visible text per running row of the Fixed panel, keyed by the payee shown."""
    chunks = re.findall(r'<summary class="row">.*?</summary>', panel, re.S)
    return {re.search(r'<span class="who">(.*?)</span>', c).group(1).strip(): _text(c) for c in chunks}  # a cut name may end in a space


def test_fixed_panel_lists_each_fixed_cost_like_section_4(fixtures_audit):
    panel = _panel(view.html(fixtures_audit), "fixed")
    rows = _section_4_rows(fixtures_audit)
    assert len(rows) == len(fixtures_audit.fixed) > 0
    assert any(was for *_, was in rows), "fixtures hold a price change"
    html_rows = _fixed_rows(panel)  # keyed by payee: the panel groups rows by signal, the report does not
    assert len(html_rows) == len(rows)
    for payee, _, amount, _, was in rows:
        text = html_rows[escape(payee)]
        assert text.startswith(amount), (text, payee, amount)
        assert ("since last price" in text) == (was is not None)


def _chip(amount: str, was: str) -> str:
    """The chip text expected from a section 4 row: change since the price before, signed, and its percent."""
    now, before = D(amount.removeprefix("EUR ")), D(was.removeprefix("EUR "))
    pct = f", {'+' * (now > before)}{report._pct((now - before) / before)}" if before else ""
    return f"{now - before:+.2f} since last price{pct}"


@pytest.mark.parametrize("was, chip", [(None, "+30.00 since last price, +8.6%"), (D("-400"), "-20.00 since last price, -5.0%"),
                                       (D(0), "+380.00 since last price")])
def test_price_change_chip_matches_the_section_4_was_line(fixtures_audit, was, chip):
    a = fixtures_audit if was is None else replace(
        fixtures_audit, fixed=(replace(fixtures_audit.fixed[0], was_eur=was), *fixtures_audit.fixed[1:]))
    html_rows = _fixed_rows(_panel(view.html(a), "fixed"))
    changed = [(p, m, w) for p, _, m, _, w in _section_4_rows(a) if w is not None]
    assert len(changed) == 1
    for payee, amount, before in changed:
        assert _chip(amount, before) == chip
        assert chip in html_rows[escape(payee)]


def _details(panel: str) -> dict[str, str]:
    """Visible text of each detail pane, keyed by the payee of its row."""
    return {re.search(r'<span class="who">(.*?)</span>', d).group(1).strip(): _text(d.split("</summary>")[1])
            for d in re.findall(r"<details>.*?</details>", panel, re.S)}


def test_each_running_cost_opens_a_detail_pane_like_section_4(fixtures_audit):
    """Signal, per month, per year, price before, share of fixed costs; script-free, so details and summary."""
    panel = _panel(view.html(fixtures_audit), "fixed")
    panes = _details(panel)
    rows = _section_4_rows(fixtures_audit)
    assert len(panes) == len(rows) == len(fixtures_audit.fixed)
    total = sum((D(r[2].removeprefix("EUR ")) for r in rows), D(0))
    for payee, signal, month, year, was in rows:
        share = report._pct(D(month.removeprefix("EUR ")) / total)
        expected = (f"signal {signal} per month {month} per year {year}"
                    + (f" price before {was} per month" if was else "") + f" share of fixed costs {share}")
        assert panes[escape(payee)] == expected
    assert "<details" not in panel.split("Ended, not counted")[1]  # ended rows are outside the share


def test_print_shows_every_detail_pane_open(fixtures_audit):
    """Print shows every panel, so a closed pane prints its facts too.

    Reads the CSS only; checked by hand with Chrome 156 print-to-pdf (3 pages, panes open).
    """
    page = view.html(fixtures_audit)
    printed = page[page.index("@media print"):page.index("</style>")]
    assert "details::details-content" in printed and "content-visibility: visible" in printed
    assert ".win { display: block; overflow: visible; }" in printed  # Chrome clips a clipped grid to page one


def test_detail_pane_survives_zero_fixed_costs(fixtures_audit):
    a = replace(fixtures_audit, fixed=(replace(fixtures_audit.fixed[0], monthly_eur=D(0), was_eur=None),))
    assert "share of fixed costs n/a" in _text(_panel(view.html(a), "fixed"))


def _signal_variants(a):
    split = replace(a.fixed[0], annual_eur=D("-10.005"))  # an interval price need not be whole cents
    return {"fixtures": a, "one signal": replace(a, fixed=a.fixed[:1]), "none": replace(a, fixed=()),
            "monthly first": replace(a, fixed=a.fixed[::-1]),
            "half cents": replace(a, fixed=(split, replace(split, payee="other", was_eur=None)))}


@pytest.mark.parametrize("name", ["fixtures", "one signal", "none", "monthly first", "half cents"])
def test_fixed_panel_groups_running_costs_by_signal_with_count_and_per_year(fixtures_audit, name):
    """Guard: each header counts and sums its own section 4 rows, and the headers add up to section 4."""
    a = _signal_variants(fixtures_audit)[name]
    rows = _section_4_rows(a)
    panel = _panel(view.html(a), "fixed")
    parts = re.split(r'<h3 class="grp">(.*?)</h3>', panel)[1:]  # header, its rows, header, its rows, ...
    signals = [s for s in ("standing order", "monthly") if any(r[1] == s for r in rows)]
    assert len(parts) == 2 * len(signals)
    total = D(0)
    for signal, head, body in zip(signals, parts[::2], parts[1::2]):
        mine = [r for r in rows if r[1] == signal]
        per_year = sum((D(r[3].removeprefix("EUR ")) for r in mine), D(0))
        assert _text(head) == f"{signal.capitalize()}: {report.plural(len(mine), 'cost')}, {report._eur(per_year)} per year"
        assert list(_fixed_rows(body)) == [escape(r[0]) for r in mine]  # section 4 order within the group
        total += per_year
    assert total == sum((D(r[3].removeprefix("EUR ")) for r in rows), D(0))


def test_fixed_panel_keeps_a_signal_it_does_not_know(fixtures_audit):
    a = replace(fixtures_audit, fixed=(*fixtures_audit.fixed, replace(fixtures_audit.fixed[0], payee="x", signal="yearly")))
    assert "Yearly: 1 cost" in _text(_panel(view.html(a), "fixed"))


@pytest.mark.parametrize("payee, initial", [("vermieter muster", "V"), ("*synthai", "S"), ("\u00e4rztehaus", "A"),
                                            ("<script>&", "S"), ("**", "")])
def test_each_row_shows_the_payee_initial_in_a_circle(fixtures_audit, payee, initial):
    a = replace(fixtures_audit, fixed=(replace(fixtures_audit.fixed[0], payee=payee),),
                ended=(replace(fixtures_audit.ended[0], payee=payee),))
    panel = _panel(view.html(a), "fixed")
    assert panel.count(f'<i class="ini" aria-hidden="true">{initial}</i>') == 2  # the running row and the ended row
    assert 'class="dot"' not in panel


def _section_4_ended(audit):
    """(payee, last paid, per month) per ended group, read from report section 4."""
    lines = view.sections(report.render(audit))[1]["4"]
    if "   Ended, not counted in ratio or margin" not in lines:
        return []
    start = lines.index("   Ended, not counted in ratio or margin") + 2
    rows = [l for l in lines[start:lines.index("", start)] if not l.startswith("   Stopped ")]
    return [re.match(r"   (.{1,28}?)\s+(?:standing order|monthly)\s+(\S+)\s+(EUR \S+)", l).groups() for l in rows]


def test_fixed_panel_lists_each_ended_group_like_section_4(fixtures_audit):
    """Ended groups leave the totals, so the page shows them, signed and dated, under their own heading."""
    rows = _section_4_ended(fixtures_audit)
    assert len(rows) == len(fixtures_audit.ended) > 0
    panel = _panel(view.html(fixtures_audit), "fixed")
    assert "Ended, not counted in ratio or margin" in _text(panel)
    html_rows = re.findall(r'<div class="row ended">.*?</div>', panel, re.S)
    assert len(html_rows) == len(rows)
    for (payee, last, amount), chunk in zip(rows, html_rows):
        text = _text(chunk)
        assert text.startswith(amount) and payee in text and f"last paid {last}" in text, (text, payee, last, amount)


@pytest.mark.parametrize("ended", ["fixtures", "cost and pay"])
def test_fixed_panel_totals_what_stopped_like_section_4(fixtures_audit, ended):
    """The report's "Stopped ..." lines sit under the ended rows, word for word."""
    a = fixtures_audit
    if ended == "cost and pay":
        a = replace(a, ended=(*a.ended, replace(a.ended[0], payee="old employer", sum_eur=D("4000"), monthly_eur=D("2000"))))
    lines = [l.strip() for l in view.sections(report.render(a))[1]["4"] if l.startswith("   Stopped ")]
    assert len(lines) == (1 if ended == "fixtures" else 2)
    text = _text(_panel(view.html(a), "fixed"))
    for line in lines:
        assert " ".join(line.split()) in text, line


def test_fixed_panel_has_no_ended_group_without_ended_groups(fixtures_audit):
    panel = _panel(view.html(replace(fixtures_audit, ended=())), "fixed")
    assert "Ended" not in panel and 'class="row ended"' not in panel


def test_fixed_panel_footnotes_are_the_section_4_footnotes_only(fixtures_audit):
    notes = re.findall(r'<p class="note">(.*?)</p>', _panel(view.html(fixtures_audit), "fixed"))
    assert notes == ["Per month is the median (middle value) of the last 3 payments.",
                     "Other fixed costs use the average per month.",
                     "The tool finds quarterly and yearly payments only as standing orders."]


@pytest.mark.parametrize("name", ["fixtures", "half cents"])
def test_fixed_panel_title_carries_the_total_per_month(fixtures_audit, name):
    """The title adds up the per month column of section 4 as printed."""
    a = _signal_variants(fixtures_audit)[name]
    if name == "half cents":
        a = replace(a, fixed=tuple(replace(r, monthly_eur=D("-0.005")) for r in a.fixed))
    total = sum((D(r[2].removeprefix("EUR ")) for r in _section_4_rows(a)), D(0))
    assert f"Fixed costs: {report._eur(total)} per month" in _text(_panel(view.html(a), "fixed"))


def test_fixed_panel_says_none_detected_like_section_4(fixtures_audit):
    a = replace(fixtures_audit, fixed=())
    assert "   none detected" in view.sections(report.render(a))[1]["4"]
    panel = _text(_panel(view.html(a), "fixed"))
    assert "none detected" in panel and f"Fixed costs: {report._eur(D(0))} per month" in panel


def test_fixed_panel_keeps_the_section_4_footnotes(fixtures_audit):
    panel = _text(_panel(view.html(fixtures_audit), "fixed"))
    assert "Per month is the median (middle value) of the last 3 payments." in panel
    assert "Other fixed costs use the average per month." in panel
    assert "quarterly and yearly payments only as standing orders." in panel
    assert "needs 3 or more months" in _text(_panel(view.html(replace(fixtures_audit, months=D(1))), "fixed"))


def test_variable_panel_is_a_table_of_section_5(fixtures_audit):
    panel = _panel(view.html(fixtures_audit), "variable")
    assert "<table" in panel
    text = _text(panel)
    for name, eur, share, n in fixtures_audit.payees:
        assert f"{report._ascii(name)[:30]} {report._eur(eur)} {report._pct(share)} {n}" in text
    assert "Refunds reduce the amount spent." in text
    assert "This list leaves out fixed costs and transfers." in text


@pytest.mark.parametrize("tab,key", [("transfers", "3"), ("logs", "1")])
def test_text_panels_are_the_report_slices_byte_for_byte(fixtures_audit, tab, key):
    body = "\n".join(view.sections(report.render(fixtures_audit))[1][key][1:])
    panel = _panel(view.html(fixtures_audit), tab)
    assert f"<pre>{escape(body)}</pre>" in panel


def test_a_payee_without_a_name_says_so_on_every_tab(fixtures_audit):
    a = replace(fixtures_audit, streams={"": D("1")}, payees=(("", D("5"), D("1"), 1),),
                fixed=(replace(fixtures_audit.fixed[0], payee=""),))
    assert view.html(a).count("no name") == 5  # Numbers holds three, Fixed and Variable one each


def test_html_escapes_payee_names_end_to_end(fixtures_audit):
    evil = "<script>&"
    a = replace(fixtures_audit, streams={evil: D("1")}, payees=((evil, D("5"), D("1"), 1),),
                fixed=(replace(fixtures_audit.fixed[0], payee=evil),))
    page = view.html(a)
    assert "<script" not in page and page.count("&lt;script&gt;&amp;") >= 3


def test_phone_tabs_are_tappable_and_all_visible_and_log_lines_wrap(fixtures_audit):
    """Below 700px each tab is at least 44px tall, the five tabs share the row
    without scrolling, and the fixed-width panels wrap in place of cutting lines off."""
    page = view.html(fixtures_audit)
    phone = page[page.index("@media (max-width: 700px)"):page.index("@media print")]
    assert ".side label { flex: 1 0 auto; min-height: 44px;" in phone
    assert "pre { white-space: pre-wrap; overflow-wrap: anywhere; }" in phone
    assert "overflow-x: auto; gap" not in phone  # the tab row no longer scrolls sideways
