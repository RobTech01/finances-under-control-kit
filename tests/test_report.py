"""Golden page over all synthetic fixtures, plus page-wide format rules."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck import report
from fuck.audit import audit
from fuck.detect import Recurring
from fuck.model import Transaction

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = Path(__file__).parent / "golden" / "fixtures_report.txt"


@pytest.fixture(scope="module")
def fixtures_audit():
    return audit([FIXTURES], today=date(2026, 10, 4))


def test_fixtures_page_matches_golden_file(fixtures_audit):
    assert report.render(fixtures_audit) == GOLDEN.read_text(encoding="utf-8")


def _unmatched(amount, account="Girokonto Löbau", payee="Müller Straße"):
    return Transaction(
        source="revolut", account=account, booked_date=date(2026, 7, 10),
        amount_eur=None if amount is None else Decimal(amount), currency="EUR",
        raw_amount=amount or "", payee_raw=payee, tx_id="u" * 16,
    )


def test_page_is_ascii_72_columns_without_trailing_space(fixtures_audit):
    netting = replace(
        fixtures_audit.netting,
        moves={"Giro Zürich to a very long account label that goes on and on": Decimal("5")},
        unmatched=[_unmatched("-1.00"),
                   _unmatched(None, payee="A payee name far longer than twenty chars")],
    )
    streams = {"Ünïcode payee with a name longer than forty characters": Decimal("1")}
    long = "Umsätze_" + "x" * 80 + ".csv"
    page = report.render(replace(fixtures_audit, netting=netting, streams=streams, ignored=(long,), margin=Decimal("12345.67"), files=[replace(fixtures_audit.files[0], name=long, accounts=("Giro Löbau " * 6,))], overlaps=((long, long, date(2026, 1, 1), date(2026, 1, 1)),)))
    page.encode("ascii")
    for line in page.splitlines():
        assert len(line) <= 72, (len(line), line)
        assert line == line.rstrip(), repr(line)
    assert "Muller Strasse" in page and "Lobau" in page and "Zurich" in page
    assert "     2026-07-10 Girokonto Lobau                 n/a A payee name far lon" in page


def test_short_window_says_interval_detection_needs_three_months(fixtures_audit):
    note = "   Finding monthly payments from their dates needs 3 or more months.\n   This page covers 1.0 months.\n"
    assert note not in report.render(replace(fixtures_audit, months=Decimal("2.96")))  # prints 3.0
    assert "\n\n" + note in report.render(replace(fixtures_audit, months=Decimal(1)))  # notes set apart


def test_fixed_costs_set_their_notes_apart_with_a_blank_line(fixtures_audit):
    assert "\n\n   Per month is the median (middle value) of the last 3 payments" in report.render(fixtures_audit)


def test_under_three_months_the_ratio_and_margin_rows_say_n_a(fixtures_audit):
    short, ok = (report.render(replace(fixtures_audit, months=Decimal(m), margin=Decimal(5))) for m in ("2.94", "2.96"))
    for row in ("fixed-cost ratio", "recurring margin"):
        assert f"   {row:<19}     n/a  (needs 3 months)\n" in short
        assert f"   {row:<19}     n/a" not in ok
    assert "EUR per month, current prices" in ok and "EUR per month" not in short


def test_a_payee_without_a_name_says_so(fixtures_audit):
    """Interest from Trade Republic has no payee. A number with no label beside it helps nobody."""
    one = Decimal(1)
    page = report.render(replace(fixtures_audit, streams={"": one}, payees=(("", Decimal(5), one, 2),)))
    assert f"\n   {'income streams':<19}{'100.0%':>8}  no name\n" in page
    assert f"\n   {'no name':<30} {'EUR 5.00':>14} " in page


def test_a_missing_paypal_export_is_named_only_when_bank_debits_prove_it(fixtures_audit):
    no_paypal = tuple(f for f in fixtures_audit.files if f.dialect != "paypal")
    proven = report.render(replace(fixtures_audit, files=no_paypal, paypal_spending=Decimal("12.5")))
    assert ("   No PayPal export was given.\n"
            "      Bank debits to PayPal (EUR 12.50) count as spending.\n") in proven
    unproven = report.render(replace(fixtures_audit, files=no_paypal, paypal_spending=Decimal("0")))
    assert "PayPal export" not in unproven


def test_a_changed_price_shows_what_it_was(fixtures_audit):
    rent = fixtures_audit.fixed[0]
    raised = replace(rent, monthly_eur=Decimal("-520"), annual_eur=Decimal("-6240"),
                     was_eur=Decimal("-350"))
    page = report.render(replace(fixtures_audit, fixed=(raised,)))
    assert "EUR 520.00  EUR 6240.00\n     was EUR 350.00 per month\n" in page


def test_largest_payees_section_lists_spend_share_and_payments(fixtures_audit):
    payees = (("amzn mktp de", Decimal("412.3"), Decimal("0.182"), 14),
              ("2 more payees", Decimal("19"), Decimal("0.0084"), 2))
    page = report.render(replace(fixtures_audit, payees=payees))
    assert ("5. Largest variable payees\n"
            "   payee                                   spent   share  payments\n"
            "   amzn mktp de                       EUR 412.30   18.2%        14\n"
            "   2 more payees                       EUR 19.00    0.8%         2\n"
            "\n"
            "   Refunds reduce the amount spent.\n   This list leaves out fixed costs and transfers.\n") in page
    assert "5. Largest variable payees\n   none\n" in report.render(replace(fixtures_audit, payees=()))


def test_section_2_is_the_numbers_table(fixtures_audit):
    page = report.render(fixtures_audit).split("\n")
    start = page.index("2. The five numbers")
    assert page[start + 1:page.index("3. Moved between your accounts") - 1] == report.numbers(fixtures_audit)


def test_numbers_put_values_in_one_column_and_the_recommendation_below(fixtures_audit):
    assert report.numbers(fixtures_audit) == [
        "   check              3 issues change these numbers, see Logs",
        "",
        "   savings rate         -34.9%  below floor",
        "                                rec. min 10%, solid 15%, wealth 20%",
        "",
        "   fixed-cost ratio      16.7%  comfortable",
        "                                of EUR 2376.12 per month, all income",
        "                                rec. max 30%, ceiling 50%, critical 65%",
        "   recurring margin        n/a  no clear regular pay",
        "                                1 ended contract left out, see Fixed",
        "",
        "   income streams        85.5%  arbeitgeber ag",
        "                         13.7%  top-up by",
        "                          0.3%  test friend",
        "                          0.5%  2 more",
        "",
        "   emergency fund          n/a  no balances read. Aim for 3-12 months",
    ]


def test_with_regular_pay_the_ratio_names_it_and_the_margin_has_a_value(fixtures_audit):
    a = replace(fixtures_audit, income_basis="regular pay", monthly_income=Decimal("900"), margin=Decimal("-55.50"))
    rows = report.numbers(a)
    assert "                                of EUR 900.00 per month, regular pay" in rows
    assert "   recurring margin     -55.50  EUR per month, current prices" in rows


def test_check_line_points_at_an_existing_heading(fixtures_audit):
    page = report.render(fixtures_audit)
    assert "see Logs" in page and "\n1. Logs\n" in page


def test_ended_contracts_are_listed_under_fixed_costs_with_sign_and_last_payment(fixtures_audit):
    page = report.render(fixtures_audit).split("\n")
    start = page.index("   Ended, not counted in ratio or margin")
    assert page[start:start + 4] == [
        "   Ended, not counted in ratio or margin",
        "   payee                        signal         last paid      per month",
        "   streamsynth*monthly berlin d monthly        2026-04-03     EUR -7.99",
        "   Stopped costs: EUR 7.99 per month, EUR 95.88 per year",
    ]
    assert start < page.index("5. Largest variable payees")
    assert "4. Fixed costs by annual cost" in page  # "see Fixed" names this heading and the view's tab
    assert "streamsynth" not in "\n".join(page[page.index("4. Fixed costs by annual cost"):start])


def test_no_ended_contract_means_no_block_and_no_pointer(fixtures_audit):
    clean = replace(fixtures_audit, ended=())
    assert "Ended, not counted" not in report.render(clean)
    assert not any("ended" in line for line in report.numbers(clean))


def test_stopped_pay_is_totalled_beside_stopped_costs(fixtures_audit):
    pay = Recurring("old employer synth", "monthly", Decimal("6000.00"), Decimal("2000.00"),
                    Decimal("24000.00"), key="old employer synth", ended=date(2026, 3, 27))
    page = report.render(replace(fixtures_audit, ended=(*fixtures_audit.ended, pay))).split("\n")
    start = page.index("   Stopped costs: EUR 7.99 per month, EUR 95.88 per year")
    assert page[start + 1] == "   Stopped pay:   EUR 2000.00 per month, EUR 24000.00 per year"
