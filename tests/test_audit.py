"""audit() and the command line over synthetic exports."""

import runpy
import shutil
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck import dialects
from fuck.__main__ import main
from fuck.audit import InputError, audit
from fuck.report import render
from tests.test_dialects_camt import _file

FIXTURES = Path(__file__).parent / "fixtures"


def _folder(tmp_path, *names, **extra):
    for name in names:
        shutil.copy(FIXTURES / name, tmp_path / name)
    for name, text in extra.items():
        (tmp_path / name.replace("__", ".")).write_text(text)
    return tmp_path


def test_folder_reads_exports_and_skips_dotfiles(tmp_path):
    folder = _folder(tmp_path, "revolut_eur.csv", **{"__DS_Store": "x", "__x__csv": "x"})
    result = audit([folder], today=date(2026, 10, 4))
    assert [f.name for f in result.files] == ["revolut_eur.csv"]
    assert (result.first, result.last) == (date(2026, 7, 1), date(2026, 7, 28))
    assert result.months == Decimal(28) / Decimal("30.4375")
    assert result.run_date == date(2026, 10, 4)


def test_every_bad_file_is_listed_before_anything_is_computed(tmp_path):
    truncated = (FIXTURES / "camt052_giro.xml").read_bytes()[:900]
    (tmp_path / "cut.xml").write_bytes(truncated)
    folder = _folder(tmp_path, "revolut_eur.csv", bad1__csv="a,b\n1,2\n")
    with pytest.raises(InputError) as e:
        audit([folder, tmp_path / "nope.csv"])
    bad1, cut, nope = e.value.failures
    assert bad1.startswith("Unrecognized format for bad1.csv")
    assert cut.startswith("cannot read cut.xml: ")
    assert nope.startswith("cannot read nope.csv: ")


def test_non_utf8_csv_is_a_failure_not_a_crash(tmp_path):
    path = tmp_path / "latin.csv"
    path.write_bytes((FIXTURES / "revolut_eur.csv").read_bytes() + b"x,\xff\n")
    with pytest.raises(InputError) as e:
        audit([path])
    assert e.value.failures == ["cannot read latin.csv: not UTF-8 text"]


def test_savings_rate_without_income_is_na_without_band(tmp_path):
    path = tmp_path / "spend.csv"
    path.write_text(
        "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
        "CARD_PAYMENT,Current,2026-07-03 08:15:02,2026-07-04 06:10:11,SHOP,-4.50,0.00,EUR,COMPLETED,1.00\n"
    )
    result = audit([path])
    assert (result.rate, result.rate_band, result.streams) == (None, "n/a", {})


def test_main_without_command_prints_usage(capsys):
    for argv in ([], ["audit"], ["foo", "x.csv"]):
        assert main(argv) == 2
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith("usage: python -m fuck audit [--html OUT] <file-or-folder>...\n")


def test_old_python_gets_one_line_instead_of_a_traceback(monkeypatch):
    monkeypatch.setattr(sys, "version_info", (3, 9, 6))
    monkeypatch.delitem(sys.modules, "fuck.__main__")  # fresh run, no runpy warning
    with pytest.raises(SystemExit) as e:
        runpy.run_module("fuck.__main__", run_name="__main__")
    assert str(e.value).startswith("fuck needs Python 3.10 or newer. This is 3.9.")


def test_main_bad_file_exits_2_with_no_page(tmp_path, capsys):
    folder = _folder(tmp_path, bad1__csv="a,b\n1,2\n")
    assert main(["audit", str(folder)]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "fuck audit: cannot read 1 file. No page printed.\n\n"
        "Unrecognized format for bad1.csv. Format report (values masked, read it before you share it):\na,a\n9,9\n\n"
        "Fix or remove these files and run again. Unzip a ZIP from your bank first.\n"
    )


def test_main_empty_folder_exits_1(tmp_path, capsys):
    assert main(["audit", str(tmp_path)]) == 1
    assert capsys.readouterr() == ("", "no transactions found in 0 files\n")


def test_main_prints_page_to_stdout(capsys):
    assert main(["audit", str(FIXTURES)]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert "1. Logs" in out


def _page(*paths):
    return render(audit(list(paths), today=date(2026, 10, 4)))


def test_logs_say_that_only_the_given_files_count_and_accuse_no_format(tmp_path):
    """A format with no file and no trace in the input is not named: the tool
    cannot know which banks a person has, so it states the limit once."""
    page = _page(_folder(tmp_path, "revolut_eur.csv"))
    assert "   1 file, 8 rows, 1 format\n" in page
    assert ("   Only these files are counted. An account that you did not\n"
            "   export is absent from each number.\n") in page
    logs = page.split("2. The five numbers")[0]
    assert "NOT PROVIDED" not in logs and "PayPal" not in logs and "camt" not in logs


def test_folder_names_files_it_did_not_read(tmp_path):
    (tmp_path / "bank.zip").write_bytes(b"PK")
    (tmp_path / "old").mkdir()
    folder = _folder(tmp_path, "revolut_eur.csv", **{"__DS_Store": "x", "__x__csv": "x"})
    result = audit([folder])
    assert [f.name for f in result.files] == ["revolut_eur.csv"]
    assert result.ignored == ("bank.zip", "old")
    assert "   The tool skipped these items, which are not exports:\n      bank.zip\n      old\n" in render(result)


_PAYPAL_DEBIT = """<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08">
<BkToCstmrAcctRpt><Rpt>
<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id></Acct>
<Ntry>
<Amt Ccy="EUR">32.00</Amt><CdtDbtInd>DBIT</CdtDbtInd>
<Sts><Cd>BOOK</Cd></Sts>
<BookgDt><Dt>{day}</Dt></BookgDt>
<AcctSvcrRef>2026060300000001000</AcctSvcrRef>
<NtryDtls><TxDtls><RltdPties>
<Cdtr><Pty><Nm>PayPal Europe S.a r.l.</Nm></Pty></Cdtr>
</RltdPties></TxDtls></NtryDtls>
</Ntry>
</Rpt></BkToCstmrAcctRpt></Document>
"""


@pytest.mark.parametrize(("paypal", "day", "line"), [
    (True, "2026-06-03", None),  # inside the PayPal export span: a move
    (True, "2026-06-22", "   bank debits to PayPal counted as spending: EUR 32.00\n"),
    (False, "2026-06-22", "   No PayPal export was given.\n      Bank debits to PayPal (EUR 32.00) count as spending.\n"),
])
def test_bank_debit_to_paypal_outside_its_span_is_named_once(tmp_path, paypal, day, line):
    folder = _folder(tmp_path, *["paypal_activity.csv"][:paypal])
    (folder / "giro.xml").write_text(_PAYPAL_DEBIT.format(day=day))
    page = _page(folder)
    assert page.count("ebits to PayPal") == (line is not None)
    assert line is None or line in page
    assert max(map(len, page.splitlines())) <= 72


def _paypal(folder, name, *days):
    header, row = (FIXTURES / "paypal_activity.csv").read_text(encoding="utf-8-sig").splitlines()[:2]
    (folder / name).write_text("\n".join([header, *(
        row.replace("01/06/2026", day).replace("TESTTXN00000001", f"{name}{i}") for i, day in enumerate(days))]) + "\n")


def test_a_bank_debit_in_a_hole_between_two_paypal_files_counts_as_spending(tmp_path):
    """No PayPal row explains it, so leaving it out would lower the spending.

    The bank books up to 4 business days after PayPal, so the debit of 2024-12-26 belongs to the first file.
    """
    _paypal(tmp_path, "pp-2024.csv", "02/01/2024", "20/12/2024")
    _paypal(tmp_path, "pp-2026.csv", "05/01/2026", "20/12/2026")
    paypal = ("Cdtr", "PayPal Europe S.a r.l.")
    _file(tmp_path, ("10.00", "DBIT", "2024-06-03", *paypal), ("11.00", "DBIT", "2024-12-26", *paypal),
          ("40.00", "DBIT", "2025-02-03", *paypal), ("60.00", "DBIT", "2026-01-02", *paypal),
          ("13.00", "DBIT", "2026-01-05", *paypal))
    result = audit([tmp_path], today=date(2026, 12, 23))
    assert result.paypal_gaps == ((date(2024, 12, 20), date(2026, 1, 5), Decimal("100.00")),)
    assert result.paypal_spending == Decimal("100.00")
    page = render(result)
    assert ("   The PayPal files have no rows from 2024-12-20 to 2026-01-05.\n"
            "      Bank debits to PayPal in that time (EUR 100.00) count as spending.\n") in page
    assert max(map(len, page.splitlines())) <= 72


def test_a_quiet_time_between_two_paypal_files_is_no_hole_without_a_bank_debit(tmp_path):
    _paypal(tmp_path, "pp-2024.csv", "02/01/2024", "20/12/2024")
    _paypal(tmp_path, "pp-2026.csv", "05/01/2026", "20/12/2026")
    result = audit([tmp_path], today=date(2026, 12, 23))
    assert result.paypal_gaps == () and "The PayPal files have no rows" not in render(result)


def test_a_short_break_between_two_paypal_files_stays_covered(tmp_path):
    _paypal(tmp_path, "pp-1.csv", "02/01/2026", "20/05/2026")
    _paypal(tmp_path, "pp-2.csv", "20/06/2026", "20/12/2026")  # 31 days later
    _file(tmp_path, ("40.00", "DBIT", "2026-06-08", "Cdtr", "PayPal Europe S.a r.l."))
    assert audit([tmp_path], today=date(2026, 12, 23)).paypal_spending == 0


@pytest.mark.parametrize(("other", "overlap"), [
    ("revolut_eur_window.csv", True), ("revolut_usd.csv", False),
])
def test_revolut_files_of_one_account_sharing_dates_are_flagged(tmp_path, other, overlap):
    result = audit([_folder(tmp_path, "revolut_eur.csv", other)])
    expected = (("revolut_eur.csv", other, date(2026, 7, 4), date(2026, 7, 10)),)
    assert result.overlaps == (expected if overlap else ())


def test_uppercase_suffix_is_read_and_header_only_export_is_named(tmp_path):
    shutil.copy(FIXTURES / "revolut_usd.csv", tmp_path / "USD.CSV")
    (tmp_path / "empty.csv").write_text((FIXTURES / "revolut_eur.csv").read_text().splitlines()[0] + "\n")
    page = _page(tmp_path)
    assert "   USD.CSV (revolut)\n" in page
    assert "   empty.csv (revolut)\n     no transactions\n     0 rows, 0 skipped\n" in page


def test_with_no_regular_pay_the_ratio_uses_all_income_and_the_margin_is_unknown():
    a = audit([FIXTURES], today=date(2026, 10, 4))
    assert not [r for r in (*a.fixed, *a.ended) if r.sum_eur > 0]
    assert (a.income_basis, a.margin) == ("all income", None)
    assert a.fixed_ratio == -sum(r.monthly_eur for r in a.fixed) / a.monthly_income


def test_fixed_cost_ratio_divides_by_recurring_income_when_found(tmp_path):
    head = "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
    row = "{t},Current,2026-{m:02d}-{d:02d} 08:00:00,2026-{m:02d}-{d:02d} 09:00:00,{p},{a},0.00,EUR,COMPLETED,1.00\n"
    rows = [row.format(t="SALARY", m=m, d=27, p="ARBEITGEBER SYNTH", a=a)
            for m, a in ((3, "2000.00"), (4, "2010.00"), (5, "1990.00"), (6, "2005.00"))]
    rows += [row.format(t="CARD_PAYMENT", m=m, d=2, p="GYM SYNTH", a="-200.00") for m in (3, 4, 5, 6)]
    rows.append(row.format(t="SALARY", m=6, d=10, p="ONE OFF SYNTH", a="5000.00"))
    (tmp_path / "r.csv").write_text(head + "".join(rows))
    a = audit([tmp_path / "r.csv"])
    assert a.fixed_ratio == Decimal("200.00") / Decimal("2005.00")  # median of the last 3 paychecks
    assert (a.income_basis, a.monthly_income) == ("regular pay", Decimal("2005.00"))


_REVOLUT_HEAD = "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"


def _revolut(tmp_path, *rows):
    line = "{},Current,2026-{:02d}-{:02d} 08:00:00,2026-{:02d}-{:02d} 09:00:00,{},{},0.00,EUR,COMPLETED,1.00\n"
    text = "".join(line.format(t, m, d, m, d, p, a) for t, m, d, p, a in rows)
    (tmp_path / "r.csv").write_text(_REVOLUT_HEAD + text)
    return audit([tmp_path / "r.csv"])


def test_largest_payees_group_order_references_and_net_refunds(tmp_path):
    a = _revolut(
        tmp_path,
        *(("CARD_PAYMENT", m, 2, "GYM SYNTH", "-30.00") for m in (3, 4, 5, 6)),
        ("CARD_PAYMENT", 3, 9, "AMZN Mktp DE*AB12CD", "-40.00"),
        ("CARD_PAYMENT", 4, 9, "AMZN Mktp DE*ZZ99XY", "-25.00"),
        ("CARD_REFUND", 4, 20, "AMZN Mktp DE*ZZ99XY", "15.00"),
        ("CARD_PAYMENT", 5, 9, "PAYPAL *SHOPSYNTH", "-60.00"),
        ("CARD_PAYMENT", 6, 9, "BAKERY SYNTH", "-5.00"),
    )
    assert [(name, spent, n) for name, spent, _, n in a.payees] == [
        ("shopsynth", Decimal("60.00"), 1),          # PayPal names the merchant after the star
        ("amzn mktp de", Decimal("50.00"), 2),       # order references cut, refund netted
        ("bakery synth", Decimal("5.00"), 1),
    ]                                                # the gym recurs: a fixed cost, not listed
    assert a.payees[0][2] == Decimal(60) / 115


def test_payees_past_the_top_ten_collapse_into_one_line(tmp_path):
    a = _revolut(tmp_path, *(("CARD_PAYMENT", 6, 1 + i, f"SHOP {chr(65 + i)}", f"-{20 - i}.00")
                             for i in range(12)))
    assert len(a.payees) == 11
    assert a.payees[0][:2] == ("shop a", Decimal("20.00"))
    assert a.payees[-1] == ("2 more payees", Decimal("19.00"), Decimal(19) / 174, 2)
    assert sum(p[2] for p in a.payees).quantize(Decimal("0.0001")) == 1


def test_unmatched_transfer_candidates_are_not_payees(tmp_path):
    a = _revolut(tmp_path, ("TRANSFER", 6, 2, "To EUR Savings", "-200.00"),
                 ("CARD_PAYMENT", 6, 3, "BAKERY SYNTH", "-5.00"))
    assert [p[0] for p in a.payees] == ["bakery synth"]


def test_visa_card_references_name_their_merchants():
    a = audit([FIXTURES], today=date(2026, 10, 4))
    running = {r.payee: r for r in a.fixed}["synthai *subscr synthai.com us"]
    stopped = {r.payee: r for r in a.ended}["streamsynth*monthly berlin de"]
    assert running.monthly_eur == Decimal("-17.10")       # median of an FX swing
    assert stopped.monthly_eur == Decimal("-7.99")        # stopped: its last price
    payees = {name: (spent, n) for name, spent, _, n in a.payees}
    assert payees["synthmarkt online de"] == (Decimal("40.00"), 1)  # card refund netted
    assert "lastschrift" not in payees


def test_a_rent_raise_prices_at_the_new_amount_and_keeps_the_old_one():
    rent = next(r for r in audit([FIXTURES], today=date(2026, 10, 4)).fixed if r.payee == "vermieter muster")
    assert (rent.signal, rent.monthly_eur, rent.was_eur) == ("standing order", Decimal("-380.00"), Decimal("-350.00"))


def test_a_card_top_up_pairs_with_its_bank_debit():
    a = audit([FIXTURES], today=date(2026, 10, 4))
    assert a.netting.moves["Testbank 6199 to Revolut Current EUR"] == Decimal("900.00")
    assert [tx.amount_eur for tx in a.netting.unmatched if "top-up" in tx.payee_norm] == [Decimal("400.00")]


def test_an_ended_contract_leaves_the_totals_and_the_payees(tmp_path):
    a = _revolut(
        tmp_path,
        *(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2000.00") for m in range(3, 9)),
        *(("CARD_PAYMENT", m, 5, "STREAMFLIX SYNTH", "-10.00") for m in range(3, 9)),
        *(("CARD_PAYMENT", m, 2, "GYM SYNTH", "-30.00") for m in (3, 4, 5)),
    )
    assert [r.payee for r in a.fixed] == ["streamflix synth"]
    assert [(r.payee, r.ended) for r in a.ended] == [("gym synth", date(2026, 5, 2))]
    assert a.margin == Decimal("1990.00")
    assert a.fixed_ratio == Decimal("10.00") / Decimal("2000.00")
    assert "gym synth" not in [p[0] for p in a.payees]


def test_ended_pay_never_counts_as_income_for_ratio_or_margin(tmp_path):
    a = _revolut(
        tmp_path,
        *(("SALARY", m, 27, "OLD EMPLOYER SYNTH", "2000.00") for m in (1, 2, 3)),
        *(("CARD_PAYMENT", m, 2, "GYM SYNTH", "-30.00") for m in range(1, 9)),
    )
    assert [(r.payee, r.ended) for r in a.ended] == [("old employer synth", date(2026, 3, 27))]
    assert a.margin is None
    assert a.fixed_ratio is None  # no running pay, and the old pay is not all income either
    assert a.fixed_band == "no running pay, see Fixed"


_SMALL = tuple(("TRANSFER", m, 3, "FLATMATE SYNTH", "500.00") for m in range(1, 12))
_COSTS = tuple(("CARD_PAYMENT", m, 2, "RENT SYNTH", "-1000.00") for m in range(1, 12))


def test_a_small_running_credit_never_stands_in_for_pay_that_was_not_found(tmp_path):
    """A salary whose payee text changes gave a ratio of 200% and a negative margin beside a high savings rate."""
    a = _revolut(tmp_path, *_SMALL, *_COSTS, *(("SALARY", m, 27, f"PAY SYNTH {m}", "2500.00") for m in range(1, 12)))
    assert (a.income_basis, a.margin) == ("all income", None)
    assert round(a.monthly_income, 6) == round(Decimal(33000) / a.months, 6)
    assert a.fixed_ratio == 1000 / a.monthly_income


@pytest.mark.parametrize("new", [(), (10, 11)])
def test_when_the_main_pay_has_ended_a_small_running_credit_gives_no_ratio(tmp_path, new):
    a = _revolut(tmp_path, *_SMALL, *_COSTS, *(("SALARY", m, 27, "OLD SYNTH", "2500.00") for m in range(1, 10)),
                 *(("SALARY", m, 27, "NEW SYNTH", "2600.00") for m in new), ("CARD_PAYMENT", 11, 29, "KIOSK SYNTH", "-3.00"))
    assert [r.payee for r in a.ended] == ["old synth"]
    assert (a.fixed_ratio, a.margin, a.fixed_band) == (None, None, "larger pay has ended, see Fixed")


@pytest.mark.parametrize("old, new", [("3000.00", "2000.00"), ("5000.00", "2000.00")])
def test_a_running_job_with_lower_pay_than_the_old_one_counts(tmp_path, old, new):
    a = _revolut(tmp_path, *_COSTS, *(("SALARY", m, 27, "OLD SYNTH", old) for m in range(1, 7)),
                 *(("SALARY", m, 27, "NEW SYNTH", new) for m in range(7, 12)))
    assert [r.payee for r in a.ended] == ["old synth"]
    assert (a.fixed_ratio, a.margin) == (Decimal("0.5"), Decimal("1000.00"))


def _salary(payee, eur, months):
    return tuple(("SALARY", m, 27, payee, eur) for m in months)


@pytest.mark.parametrize("jobs", [
    _salary("JOB SYNTH A", "2500.00", range(1, 9)),
    (*_salary("JOB SYNTH A", "2500.00", range(1, 6)), *_salary("TEMP SYNTH", "900.00", range(6, 9))),
])
def test_a_side_income_never_stands_in_for_a_job_that_ended(tmp_path, jobs):
    side = tuple(("TRANSFER", m, 3, "FLATMATE SYNTH", "1300.00") for m in range(1, 12))
    a = _revolut(tmp_path, *side, *_COSTS, *jobs)
    assert (a.fixed_ratio, a.margin, a.fixed_band) == (None, None, "larger pay has ended, see Fixed")


def test_ended_side_jobs_never_hide_a_running_main_job(tmp_path):
    a = _revolut(tmp_path, *_COSTS, *_salary("ARBEITGEBER SYNTH", "2000.00", range(1, 12)),
                 *_salary("SIDE SYNTH A", "1100.00", range(1, 5)), *_salary("SIDE SYNTH B", "1100.00", range(1, 5)))
    assert (a.fixed_ratio, a.margin) == (Decimal("0.5"), Decimal("1000.00"))


def test_a_recent_small_credit_never_stands_in_for_pay_that_was_not_found(tmp_path):
    a = _revolut(tmp_path, *_COSTS, *_SMALL[8:], *(("SALARY", m, 27, f"PAY SYNTH {m}", "2500.00") for m in range(1, 11)))
    assert (a.income_basis, a.margin) == ("all income", None)


def test_irregular_income_from_before_the_salary_never_hides_it(tmp_path):
    a = _revolut(tmp_path, *_COSTS, *(("TRANSFER", m, 9, f"CLIENT SYNTH {m}", "3000.00") for m in (1, 2, 3)),
                 *(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2500.00") for m in range(4, 12)))
    assert (a.income_basis, a.fixed_ratio, a.margin) == ("regular pay", Decimal("0.4"), Decimal("1500.00"))


def test_large_one_off_payments_never_replace_the_regular_pay(tmp_path):
    pay = tuple(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2000.00") for m in range(1, 12))
    a = _revolut(tmp_path, *_COSTS, *pay, *(("TRANSFER", m, 8, "HOUSE SALE SYNTH", "60000.00") for m in (5, 6)))
    assert (a.income_basis, a.fixed_ratio, a.margin) == ("regular pay", Decimal("0.5"), Decimal("1000.00"))


def test_a_pay_cut_counts_from_the_new_pay(tmp_path):
    a = _revolut(tmp_path, *_COSTS, *(("SALARY", m, 27, "ARBEITGEBER SYNTH", "4000.00") for m in range(1, 9)),
                 *(("SALARY", m, 27, "ARBEITGEBER SYNTH", "1250.00") for m in range(9, 12)))
    assert (a.income_basis, a.fixed_ratio, a.margin) == ("regular pay", Decimal("0.8"), Decimal("250.00"))


def test_large_irregular_income_beside_a_small_running_credit_uses_all_income(tmp_path):
    jobs = tuple(("TRANSFER", m, d, f"CLIENT SYNTH {m}", "5000.00") for m, d in ((1, 20), (3, 9), (5, 2), (8, 28), (10, 4)))
    a = _revolut(tmp_path, *_SMALL, *_COSTS, *jobs)
    assert (a.income_basis, a.margin) == ("all income", None)


def test_pay_in_two_halves_a_month_uses_all_income(tmp_path):
    a = _revolut(tmp_path, *_SMALL, *_COSTS,
                 *(("SALARY", m, d, "ARBEITGEBER SYNTH", "1250.00") for m in range(1, 12) for d in (10, 25)))
    assert a.income_basis == "all income" and Decimal("0.3") < a.fixed_ratio < Decimal("0.35")


def test_several_ended_jobs_and_monthly_interest_never_read_as_all_income(tmp_path):
    jobs = tuple(("SALARY", m, 27, f"JOB SYNTH {j}", "1000.00") for m in range(1, 10) for j in "ABC")
    interest = tuple(("INTEREST", m, 1 + m * 5 % 27, f"INTEREST SYNTH {m}", "0.50") for m in range(1, 12))
    a = _revolut(tmp_path, *_COSTS, *jobs, *interest)
    assert (a.fixed_ratio, a.fixed_band) == (None, "no running pay, see Fixed")


def test_a_change_of_bank_never_hides_the_regular_pay(tmp_path):
    line = "{},{},2026-{:02d}-{:02d} 08:00:00,2026-{:02d}-{:02d} 09:00:00,{},{},0.00,EUR,COMPLETED,1.00\n"
    for product, months in (("Current", range(1, 7)), ("Savings", range(7, 13))):
        rows = [row for m in months for row in (("SALARY", 27, "ARBEITGEBER SYNTH", "2500.00"), ("CARD_PAYMENT", 2, "RENT SYNTH", "-1000.00"),
                                                ("TRANSFER", 14, f"BUYER SYNTH {m}", "700.00")) for row in [(m, *row)]]
        (tmp_path / f"{product}.csv").write_text(_REVOLUT_HEAD + "".join(line.format(t, product, m, d, m, d, p, a) for m, t, d, p, a in rows))
    a = audit([tmp_path])
    assert (a.income_basis, a.fixed_ratio, a.margin) == ("regular pay", Decimal("0.4"), Decimal("1500.00"))


def test_refunds_from_a_shop_in_every_month_still_lower_spending(tmp_path):
    shop = tuple(("CARD_PAYMENT", m, d, "SHOP SYNTH", "-100.00") for m in range(3, 9) for d in (4, 13, 21))
    back = tuple(("CARD_REFUND", m, d, "SHOP SYNTH", "50.00") for m in range(3, 9) for d in (9, 24))
    a = _revolut(tmp_path, *_PAY, *shop, *back)
    assert a.rate == Decimal(12000 - 1200) / Decimal(12000)
    assert list(a.streams) == ["arbeitgeber synth"]


def test_a_shorter_export_of_one_account_ends_none_of_its_contracts(tmp_path):
    line = "{},{},2026-{:02d}-{:02d} 08:00:00,2026-{:02d}-{:02d} 09:00:00,{},{},0.00,EUR,COMPLETED,1.00\n"
    current = "".join(line.format("CARD_PAYMENT", "Current", m, 2, m, 2, "GYM SYNTH", "-30.00") for m in (3, 4, 5))
    savings = "".join(line.format("SALARY", "Savings", m, 27, m, 27, "ARBEITGEBER SYNTH", "2000.00")
                      for m in range(3, 10))
    (tmp_path / "current.csv").write_text(_REVOLUT_HEAD + current)
    (tmp_path / "savings.csv").write_text(_REVOLUT_HEAD + savings)
    a = audit([tmp_path])
    assert ([r.payee for r in a.fixed], a.ended) == (["gym synth"], ())
    assert a.margin == Decimal("1970.00")


_PAY = tuple(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2000.00") for m in range(3, 9))


def test_a_refund_lowers_spending_instead_of_adding_income(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 5, 9, "SHOP SYNTH", "-80.00"),
                 ("CARD_REFUND", 5, 20, "SHOP SYNTH", "80.00"))
    assert a.rate == Decimal(1)                       # 12000 in, 80 - 80 spent
    assert list(a.streams) == ["arbeitgeber synth"]


def test_a_refund_above_the_purchase_keeps_the_rest_as_income(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 5, 9, "AMZN Mktp DE*AB12", "-25.00"),
                 ("CARD_REFUND", 5, 20, "AMZN Mktp DE*ZZ99", "60.00"))
    assert a.rate == Decimal(1)
    assert a.streams["amzn mktp de*zz99"] == Decimal(35) / Decimal(12035)


def test_a_credit_from_a_payee_never_paid_stays_income(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 5, 9, "ZALANDO SE", "-120.00"),
                 ("CARD_REFUND", 5, 20, "ZALANDO PAYMENTS GMBH", "120.00"))
    assert a.rate == Decimal(12000) / Decimal(12120)
    assert "zalando payments gmbh" in a.streams


def test_monthly_refunds_of_a_subscription_are_no_pay(tmp_path):
    a = _revolut(
        tmp_path,
        *(("CARD_PAYMENT", m, 10, "SYNTHSTREAM", "-9.99") for m in range(1, 7)),
        *(("CARD_REFUND", m, 12, "SYNTHSTREAM", "9.99") for m in range(1, 4)),
        *(("CARD_PAYMENT", m, 2, "RENT SYNTH", "-900.00") for m in range(1, 7)),
    )
    assert a.ended == ()
    assert a.fixed_band != "no running pay, see Fixed"


def test_a_large_payment_to_the_employer_leaves_the_pay_running(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 4, 9, "ARBEITGEBER SYNTH", "-2500.00"))
    assert a.ended == ()
    assert a.fixed_ratio is not None and a.margin == Decimal("2000.00")


def test_pay_is_never_a_refund_of_a_payment_to_the_employer(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 4, 9, "ARBEITGEBER SYNTH", "-700.00"))
    assert a.rate == Decimal(11300) / Decimal(12000)   # 700 stays spending, all pay stays income


def test_a_zero_amount_row_is_neither_cost_nor_pay(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 5, 9, "CARD CHECK SYNTH", "0.00"))
    assert a.rate == Decimal(1)


_RENT = tuple(("CARD_PAYMENT", m, 2, "RENT SYNTH", "-900.00") for m in range(1, 9))


def test_a_refund_never_takes_a_pay_series_below_its_minimum_hits(tmp_path):
    pay = tuple(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2000.00") for m in (6, 7, 8))
    a = _revolut(tmp_path, *pay, *_RENT[5:], ("CARD_PAYMENT", 6, 1, "ARBEITGEBER SYNTH", "-2000.00"))
    assert (a.margin, a.fixed_ratio) == (Decimal("1100.00"), Decimal("0.45"))


def test_a_refund_never_hides_a_stopped_salary(tmp_path):
    pay = tuple(("SALARY", m, 27, "ARBEITGEBER SYNTH", "2000.00") for m in (1, 2, 3))
    a = _revolut(tmp_path, *pay, *_RENT, ("CARD_PAYMENT", 7, 1, "ARBEITGEBER SYNTH", "-2000.00"))
    assert [r.payee for r in a.ended] == ["arbeitgeber synth"]
    assert a.fixed_band == "no running pay, see Fixed"


def test_an_unmatched_transfer_candidate_stays_income_and_spending(tmp_path):
    a = _revolut(tmp_path, *_PAY, ("CARD_PAYMENT", 5, 9, "SHOP SYNTH", "-80.00"),
                 ("TRANSFER", 5, 20, "SHOP SYNTH", "80.00"))
    assert a.rate == Decimal(12000) / Decimal(12080)
    assert [p[:2] for p in a.payees] == [("shop synth", Decimal("80.00"))]


def _camt(tmp_path, *entries):
    return audit([_file(tmp_path, *entries)])


def test_a_friend_paying_back_nets_against_what_you_paid_them(tmp_path):
    a = _camt(tmp_path, ("2000.00", "CRDT", "2026-06-27", "Dbtr", "Arbeitgeber Synth"),
              ("50.00", "DBIT", "2026-06-09", "Cdtr", "Max Synth"),
              ("50.00", "CRDT", "2026-06-20", "Dbtr", "Max Synth"))
    assert a.rate == Decimal(1)
    assert list(a.streams) == ["arbeitgeber synth"]


def test_credits_and_debits_without_a_payee_never_net(tmp_path):
    a = _camt(tmp_path, ("2000.00", "CRDT", "2026-06-27", "Dbtr", "Arbeitgeber Synth"),
              ("1000.00", "DBIT", "2026-06-09", "Dbtr", "Kontoinhaber Test"),   # no Cdtr: payee ""
              ("1000.00", "CRDT", "2026-06-20", "Cdtr", "Kontoinhaber Test"))   # no Dbtr: payee ""
    assert a.rate == Decimal(2000) / Decimal(3000)


def test_labels_follow_registry_order_and_feed_the_usage_text(capsys):
    labels = dialects.labels()
    assert main([]) == 2
    err = capsys.readouterr().err
    assert f"Reads {', '.join(labels[:-1])} and {labels[-1]}\nexports" in err


def test_unchecked_format_gets_one_log_line_per_file(tmp_path):
    page = _page(_folder(tmp_path, "revolut_eur.csv", "paypal_activity.csv"))
    assert page.count("not yet checked on a real file") == 1
    assert "(revolut)\n     Revolut Current EUR, 2026-07-01 to 2026-07-28\n" \
           "     8 rows, 2 skipped:\n       state=PENDING 1, state=REVERTED 1\n" \
           "     not yet checked on a real file\n" in page
