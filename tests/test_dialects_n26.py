"""Tests for the N26 CSV dialect.

Every file here is invented.
The layouts come from one public importer, so no real file backs them.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck import dialects
from fuck.audit import audit
from fuck.dialects import n26
from fuck.report import render

DE = ("Datum", "Empfänger", "Kontonummer", "Transaktionstyp", "Verwendungszweck", "Kategorie",
      "Betrag (EUR)", "Betrag (Fremdwährung)", "Fremdwährung", "Wechselkurs")
EN1 = ("Date", "Payee", "Account number", "Transaction type", "Payment reference", "Category",
       "Amount (EUR)", "Amount (Foreign Currency)", "Type Foreign Currency", "Exchange Rate")
EN2 = ("Booking Date", "Value Date", "Partner Name", "Partner Iban", "Type", "Payment Reference",
       "Account Name", "Amount (EUR)", "Original Amount", "Original Currency", "Exchange Rate")
IBAN = "DE89370400440532013000"


def _line(fields):
    return ",".join(f'"{f}"' for f in fields)


def _write(tmp_path, header, *rows, name="n26.csv"):
    path = tmp_path / name
    path.write_text("\n".join([_line(header), *(_line(r) for r in rows)]) + "\n", encoding="utf-8")
    return path


def _de(day="2026-02-01", payee="SYNTH SHOP", iban="", kind="MasterCard Payment", memo="", amount="-12.50"):
    return (day, payee, iban, kind, memo, "Groceries", amount, "", "", "")


def _en2(day="2026-02-01", payee="SYNTH SHOP", iban="", kind="Presentment", memo="", account="Main", amount="-12.50"):
    return (day, day, payee, iban, kind, memo, account, amount, "", "", "")


def _sample(path):
    return path.read_bytes()[: dialects.SNIFF_BYTES]


def test_info_names_the_format_and_marks_it_unchecked():
    assert (n26.INFO.label, n26.INFO.checked) == ("N26 CSV", False)
    assert dialects.REGISTRY["n26"] is n26
    assert "N26 CSV" in dialects.labels()


@pytest.mark.parametrize("header, row", [(DE, _de()), (EN1, _de()), (EN2, _en2())])
def test_sniffs_each_known_header(tmp_path, header, row):
    path = _write(tmp_path, header, row)
    assert n26.sniffs(_sample(path)) is True
    assert dialects.sniff(_sample(path)) == "n26"


def test_sniffs_a_header_without_the_optional_category(tmp_path):
    header = tuple(c for c in DE if c != "Kategorie")
    assert n26.sniffs(_sample(_write(tmp_path, header))) is True


def test_sniffs_rejects_other_headers_and_junk(tmp_path):
    assert n26.sniffs(_sample(_write(tmp_path, ("datum", *DE[1:])))) is False  # case counts
    assert n26.sniffs(_sample(_write(tmp_path, (*DE[:-1], "Other")))) is False
    assert n26.sniffs(b"junk") is False and n26.sniffs(b"") is False


def test_parse_reads_the_german_layout(tmp_path):
    (tx,) = n26.parse(_write(tmp_path, DE, _de(iban=IBAN, memo="Einkauf", amount="-1234.56"))).transactions
    assert (tx.source, tx.account, tx.account_iban) == ("n26", "N26", None)
    assert (tx.booked_date, tx.amount_eur, tx.currency, tx.raw_amount) == (
        date(2026, 2, 1), Decimal("-1234.56"), "EUR", "-1234.56")
    assert (tx.payee_raw, tx.memo, tx.booking_type, tx.counterparty_iban) == (
        "SYNTH SHOP", "Einkauf", "MasterCard Payment", IBAN)


def test_parse_reads_the_english_v1_layout(tmp_path):
    (tx,) = n26.parse(_write(tmp_path, EN1, _de(amount="20.00"))).transactions
    assert (tx.amount_eur, tx.payee_raw, tx.account) == (Decimal("20.00"), "SYNTH SHOP", "N26")


def test_parse_reads_the_english_v2_layout_and_names_the_account(tmp_path):
    (tx,) = n26.parse(_write(tmp_path, EN2, _en2(iban=IBAN, account="Savings"))).transactions
    assert (tx.account, tx.counterparty_iban, tx.booking_type) == ("N26 Savings", IBAN, "Presentment")
    (tx,) = n26.parse(_write(tmp_path, EN2, _en2(account=""), name="b.csv")).transactions
    assert tx.account == "N26"


def test_a_value_that_is_no_iban_is_no_counterparty_iban(tmp_path):
    (tx,) = n26.parse(_write(tmp_path, DE, _de(iban="12345"))).transactions
    assert tx.counterparty_iban is None


@pytest.mark.parametrize("changes", [
    dict(amount="-12,50"),        # decimal comma
    dict(amount="1,234.56"),
    dict(amount=""),
    dict(amount="NaN"),
    dict(day="01.02.2026"),       # not an ISO date
    dict(day="2026-02-30"),
    dict(day=""),
])
def test_a_row_outside_the_expected_shape_is_skipped_as_malformed(tmp_path, changes):
    result = n26.parse(_write(tmp_path, DE, _de(**changes), _de(memo="gut")))
    assert [t.memo for t in result.transactions] == ["gut"]
    assert [s.reason for s in result.skipped] == ["malformed"]


def test_a_short_row_is_malformed_and_a_blank_line_is_ignored(tmp_path):
    path = _write(tmp_path, DE, _de())
    path.write_text(path.read_text() + '"2026-02-02","x"\n\n,,,,,,,,,\n')
    result = n26.parse(path)
    assert len(result.transactions) == 1
    assert [s.reason for s in result.skipped] == ["malformed"]


def test_identical_rows_stay_two_rows_with_stable_distinct_ids(tmp_path):
    rows = (_de(), _de(), _de(memo="anders"))
    first = n26.parse(_write(tmp_path, DE, *rows)).transactions
    again = n26.parse(_write(tmp_path, DE, *rows, name="again.csv")).transactions
    assert len({t.tx_id for t in first}) == 3
    assert [t.tx_id for t in first] == [t.tx_id for t in again]


FIXTURE = Path(__file__).parent / "n26" / "n26_giro.csv"


def test_fixture_parses_and_the_page_says_it_names_no_account_number():
    assert dialects.sniff(FIXTURE.read_bytes()[: dialects.SNIFF_BYTES]) == "n26"
    result = n26.parse(FIXTURE)
    assert len(result.transactions) == 9
    assert [s.reason for s in result.skipped] == ["malformed"]
    page = render(audit([FIXTURE], today=date(2026, 11, 28)))
    assert ("     not yet checked on a real file\n"
            "     This file names no account number. The tool may miss\n"
            "     transfers between this account and your other accounts.\n") in page


def _ids(tmp_path, header, *rows, name="x.csv"):
    return [t.tx_id for t in n26.parse(_write(tmp_path, header, *rows, name=name)).transactions]


def test_the_id_ignores_the_category_column(tmp_path):
    without = tuple(c for c in DE if c != "Kategorie")
    row = _de(memo="Einkauf")
    short = row[:5] + row[6:]
    assert _ids(tmp_path, DE, row) == _ids(tmp_path, without, short, name="b.csv")


def test_the_id_ignores_a_changed_category_and_a_trailing_space(tmp_path):
    row = _de(memo="Einkauf")
    other = row[:5] + ("Household",) + row[6:]
    spaced = (row[0], row[1] + " ", row[2], row[3], row[4] + " ", *row[5:6], row[6] + " ", *row[7:])
    base = _ids(tmp_path, DE, row)
    assert base == _ids(tmp_path, DE, other, name="b.csv")
    assert base == _ids(tmp_path, DE, spaced, name="c.csv")


def test_the_id_ignores_the_language_of_the_transaction_type(tmp_path):
    row = _de(kind="Outgoing Transfer")
    assert _ids(tmp_path, DE, row) == _ids(tmp_path, DE, (*row[:3], "Überweisung", *row[4:]), name="b.csv")


def test_different_rows_get_different_ids(tmp_path):
    rows = (_de(), _de(day="2026-02-02"), _de(payee="OTHER"), _de(memo="x"), _de(amount="-12.51"),
            _de(iban=IBAN), (*_de()[:7], "10.00", "USD", ""))
    assert len(set(_ids(tmp_path, DE, *rows))) == len(rows)


NOTE = ("This file does not name its account. Use the files of one N26",
        "account only in one run.")


def _notes(tmp_path, header, row):
    path = _write(tmp_path, header, row)
    return audit([path], today=date(2026, 11, 28)).files[0].notes


@pytest.mark.parametrize("header, row", [(DE, _de()), (EN1, _de())])
def test_a_layout_without_an_account_name_adds_the_note(tmp_path, header, row):
    assert NOTE == _notes(tmp_path, header, row)[-2:]
    assert all(len(f"     {line}") <= 72 for line in NOTE)


def test_english_v2_with_an_account_name_has_no_such_note(tmp_path):
    assert NOTE[0] not in _notes(tmp_path, EN2, _en2(account="Main"))


def test_a_lower_case_iban_still_counts(tmp_path):
    (tx,) = n26.parse(_write(tmp_path, DE, _de(iban=IBAN.lower()))).transactions
    assert tx.counterparty_iban == IBAN


def test_identical_rows_of_two_named_accounts_both_count(tmp_path):
    files = [_write(tmp_path, EN2, _en2(account=name), name=f"{name}.csv") for name in ("Main", "Joint")]
    a = audit(files)
    assert (a.rows, a.duplicates, a.overlaps) == (2, 0, ())


def test_a_file_that_names_no_account_is_flagged_beside_one_that_does(tmp_path):
    """Both may hold the same account, and then their rows count twice."""
    old = _write(tmp_path, DE, _de(), _de("2026-03-01"), name="old.csv")
    new = _write(tmp_path, EN2, _en2("2026-02-20"), _en2("2026-04-01"), name="new.csv")
    assert audit([old, new]).overlaps == (("old.csv", "new.csv", date(2026, 2, 20), date(2026, 3, 1)),)
    later = _write(tmp_path, EN2, _en2("2026-03-02"), name="later.csv")
    assert audit([old, later]).overlaps == ()
