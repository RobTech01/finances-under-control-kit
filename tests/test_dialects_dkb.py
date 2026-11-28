"""Tests for the DKB CSV dialect (2023 layout).

Every file here is invented.
The format comes from two public importers, so no real file backs it.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck import dialects
from fuck.audit import audit
from fuck.dialects import dkb
from fuck.model import SkippedRow
from fuck.report import render

HEADER = ("Buchungsdatum", "Wertstellung", "Status", "Zahlungspflichtige*r", "Zahlungsempfänger*in",
          "Verwendungszweck", "Umsatztyp", "IBAN", "Betrag (€)", "Gläubiger-ID", "Mandatsreferenz",
          "Kundenreferenz")
OWN_IBAN = "DE44500105175407324931"
OTHER_IBAN = "DE89370400440532013000"


def _line(fields, delimiter=","):
    return delimiter.join(f'"{f}"' for f in fields)


def _row(date_="01.02.26", status="Gebucht", payer="KONTOINHABER TEST", payee="SYNTH SHOP", memo="Einkauf",
         kind="Ausgang", iban="", amount="-12,50", creditor="", mandate="", reference=""):
    return (date_, date_, status, payer, payee, memo, kind, iban, amount, creditor, mandate, reference)


def _file(tmp_path, *rows, delimiter=",", above=None, name="dkb.csv"):
    above = [_line(("Girokonto", OWN_IBAN), delimiter), _line(("", ""), delimiter)] if above is None else above
    text = "\n".join([*above, _line(HEADER, delimiter), *(_line(r, delimiter) for r in rows)]) + "\n"
    path = tmp_path / name
    path.write_text(text, encoding="utf-8-sig")
    return path


def _sample(path):
    return path.read_bytes()[: dialects.SNIFF_BYTES]


def test_info_names_the_format_and_marks_it_unchecked():
    assert dkb.INFO.label == "DKB CSV"
    assert dkb.INFO.checked is False
    assert dialects.REGISTRY["dkb"] is dkb
    assert "DKB CSV" in dialects.labels()


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_sniffs_the_header_with_either_delimiter(tmp_path, delimiter):
    assert dkb.sniffs(_sample(_file(tmp_path, _row(), delimiter=delimiter))) is True
    assert dialects.sniff(_sample(_file(tmp_path, _row(), delimiter=delimiter))) == "dkb"


def test_sniffs_a_header_that_stands_below_other_lines(tmp_path):
    above = [_line(("Girokonto", OWN_IBAN)), "", _line(("Kontostand vom 01.02.2026:", "1.000,00 €")), ""]
    assert dkb.sniffs(_sample(_file(tmp_path, _row(), above=above))) is True


def test_sniffs_rejects_a_header_with_other_names_and_junk(tmp_path):
    changed = ("Buchungsdatum", *HEADER[1:-1], "Andere Spalte")
    path = tmp_path / "other.csv"
    path.write_text(_line(changed) + "\n", encoding="utf-8-sig")
    assert dkb.sniffs(_sample(path)) is False
    assert dkb.sniffs(b"not a csv at all") is False
    assert dkb.sniffs(b"") is False


def test_parse_reads_a_debit_with_the_payee_column(tmp_path):
    result = dkb.parse(_file(tmp_path, _row(payee="SYNTH SHOP", memo="Einkauf 1", iban=OTHER_IBAN,
                                            creditor="DE00ZZZ00000000000", mandate="M-1")))
    (tx,) = result.transactions
    assert (tx.source, tx.account, tx.account_iban) == ("dkb", "DKB 4931", OWN_IBAN)
    assert (tx.booked_date, tx.amount_eur, tx.currency, tx.raw_amount) == (
        date(2026, 2, 1), Decimal("-12.50"), "EUR", "-12,50")
    assert (tx.payee_raw, tx.memo, tx.booking_type) == ("SYNTH SHOP", "Einkauf 1", "Ausgang")
    assert (tx.counterparty_iban, tx.creditor_id, tx.mandate_ref) == (OTHER_IBAN, "DE00ZZZ00000000000", "M-1")
    assert (tx.mcc, tx.quality, tx.payee_norm) == (None, (), "")


def test_parse_reads_a_credit_with_the_payer_column(tmp_path):
    result = dkb.parse(_file(tmp_path, _row(payer="ARBEITGEBER AG", payee="KONTOINHABER TEST", kind="Eingang",
                                            amount="2.500,00 €")))
    (tx,) = result.transactions
    assert (tx.payee_raw, tx.amount_eur, tx.raw_amount) == ("ARBEITGEBER AG", Decimal("2500.00"), "2.500,00 €")
    assert (tx.counterparty_iban, tx.mandate_ref, tx.creditor_id) == (None, None, None)


def test_parse_reads_the_semicolon_layout_and_a_file_without_blank_line(tmp_path):
    path = _file(tmp_path, _row(), delimiter=";", above=[_line(("Tagesgeld", OWN_IBAN), ";")])
    (tx,) = dkb.parse(path).transactions
    assert (tx.account, tx.account_iban, tx.amount_eur) == ("DKB 4931", OWN_IBAN, Decimal("-12.50"))


def test_parse_reads_an_iban_written_with_spaces(tmp_path):
    above = [_line(("Girokonto", "DE44 5001 0517 5407 3249 31"))]
    (tx,) = dkb.parse(_file(tmp_path, _row(), above=above)).transactions
    assert tx.account_iban == OWN_IBAN


def test_a_file_without_an_iban_line_has_no_account_iban(tmp_path):
    (tx,) = dkb.parse(_file(tmp_path, _row(), above=[])).transactions
    assert (tx.account, tx.account_iban) == ("DKB", None)


def test_parse_skips_a_row_that_is_not_booked(tmp_path):
    result = dkb.parse(_file(tmp_path, _row(), _row(status="Vorgemerkt", memo="offen")))
    assert len(result.transactions) == 1
    (skip,) = result.skipped
    assert skip.reason == "state=Vorgemerkt"
    assert "offen" in skip.raw


@pytest.mark.parametrize("changes", [
    dict(amount="12.50"),                    # English number style
    dict(amount="1,234.56"),
    dict(amount="-12,5x"),
    dict(amount=""),
    dict(amount="NaN"),
    dict(date_="2026-02-01"),                # not dd.mm.yy
    dict(date_="31.02.26"),                  # a day that does not exist
    dict(date_=""),
    dict(kind="Umbuchung"),                  # neither Eingang nor Ausgang
    dict(kind="Eingang", amount="-12,50"),   # the type and the sign disagree
    dict(kind="Ausgang", amount="12,50"),
    dict(status=""),
])
def test_a_row_outside_the_expected_shape_is_skipped_as_malformed(tmp_path, changes):
    result = dkb.parse(_file(tmp_path, _row(**changes), _row(memo="gut")))
    assert [t.memo for t in result.transactions] == ["gut"]
    assert [s.reason for s in result.skipped] == ["malformed"]


def test_a_row_with_too_few_fields_is_skipped_as_malformed(tmp_path):
    path = _file(tmp_path, _row(memo="gut"))
    path.write_text(path.read_text(encoding="utf-8-sig") + '"01.02.26","01.02.26","Gebucht"\n',
                    encoding="utf-8-sig")
    result = dkb.parse(path)
    assert len(result.transactions) == 1
    assert result.skipped == (SkippedRow(reason="malformed", raw="['01.02.26', '01.02.26', 'Gebucht']"),)


def test_an_amount_with_a_thousands_dot_and_euro_sign_parses(tmp_path):
    (tx,) = dkb.parse(_file(tmp_path, _row(amount="-1.234,56 €"))).transactions
    assert tx.amount_eur == Decimal("-1234.56")


def test_identical_rows_stay_two_rows_with_stable_distinct_ids(tmp_path):
    rows = (_row(), _row(), _row(memo="anders"))
    first = dkb.parse(_file(tmp_path, *rows)).transactions
    again = dkb.parse(_file(tmp_path, *rows, name="again.csv")).transactions
    assert len(first) == 3
    assert len({t.tx_id for t in first}) == 3
    assert [t.tx_id for t in first] == [t.tx_id for t in again]


def test_the_same_row_gets_another_id_in_another_account(tmp_path):
    a = dkb.parse(_file(tmp_path, _row())).transactions[0]
    above = [_line(("Girokonto", OTHER_IBAN))]
    b = dkb.parse(_file(tmp_path, _row(), above=above, name="b.csv")).transactions[0]
    assert a.tx_id != b.tx_id


def test_a_skipped_row_does_not_shift_the_ids_of_later_rows(tmp_path):
    plain = dkb.parse(_file(tmp_path, _row(), _row())).transactions
    mixed = dkb.parse(_file(tmp_path, _row(), _row(status="Vorgemerkt"), _row(), name="m.csv")).transactions
    assert [t.tx_id for t in plain] == [t.tx_id for t in mixed]


def test_parse_leaves_the_check_flag_to_the_format_info(tmp_path):
    assert dkb.parse(_file(tmp_path, _row())).checked is None


FIXTURES = Path(__file__).parent
FIXTURE = FIXTURES / "dkb" / "dkb_giro.csv"


def test_fixture_is_sniffed_and_parses_into_rows_and_two_skips():
    assert dialects.sniff(FIXTURE.read_bytes()[: dialects.SNIFF_BYTES]) == "dkb"
    result = dkb.parse(FIXTURE)
    assert len(result.transactions) == 12
    assert sorted(s.reason for s in result.skipped) == ["malformed", "state=Vorgemerkt"]
    assert {t.account_iban for t in result.transactions} == {OWN_IBAN}
    assert (min(t.booked_date for t in result.transactions), max(t.booked_date for t in result.transactions)) == (
        date(2026, 1, 2), date(2026, 4, 27))


def test_fixture_audit_finds_rent_and_salary_and_flags_the_format():
    a = audit([FIXTURE], today=date(2026, 11, 28))
    assert [r.payee for r in a.fixed] == ["vermieter muster"]
    assert list(a.streams) == ["arbeitgeber ag"]
    assert "not yet checked on a real file" in render(a)


def test_fixture_transfer_is_recognised_when_the_other_account_is_exported():
    a = audit([FIXTURE, FIXTURES / "fixtures" / "camt052_giro.xml"], today=date(2026, 11, 28))
    assert "DKB 4931 to Testbank 3000" in a.netting.moves


@pytest.mark.parametrize("cell, value", [("1234,56", "1234.56"), ("-1234,56", "-1234.56"),
                                         ("-12345,60 €", "-12345.60"), ("1.234,56", "1234.56")])
def test_an_amount_with_or_without_thousands_dots_parses(tmp_path, cell, value):
    kind = "Ausgang" if cell.startswith("-") else "Eingang"
    (tx,) = dkb.parse(_file(tmp_path, _row(kind=kind, amount=cell))).transactions
    assert tx.amount_eur == Decimal(value)


@pytest.mark.parametrize("cell", ["1,234.56", "1.23,45", "12.3456,00", "1234.56"])
def test_an_english_or_misgrouped_amount_stays_malformed(tmp_path, cell):
    result = dkb.parse(_file(tmp_path, _row(amount=cell)))
    assert [s.reason for s in result.skipped] == ["malformed"]


@pytest.mark.parametrize("cell", [OWN_IBAN, f"Girokonto {OWN_IBAN}", "IBAN: DE44 5001 0517 5407 3249 31",
                                  f"Konto: {OWN_IBAN} (Haupt)"])
def test_the_iban_is_found_inside_its_cell(tmp_path, cell):
    (tx,) = dkb.parse(_file(tmp_path, _row(), above=[_line(("Girokonto", cell))])).transactions
    assert tx.account_iban == OWN_IBAN


def test_a_labelled_and_a_bare_iban_cell_give_the_same_ids(tmp_path):
    rows = (_row(), _row(), _row(memo="anders"))
    bare = dkb.parse(_file(tmp_path, *rows, above=[_line(("Girokonto", OWN_IBAN))])).transactions
    labelled = dkb.parse(_file(tmp_path, *rows, above=[_line((f"IBAN: {OWN_IBAN}",))], name="l.csv")).transactions
    assert [t.tx_id for t in bare] == [t.tx_id for t in labelled]


def test_a_four_digit_year_parses(tmp_path):
    (tx,) = dkb.parse(_file(tmp_path, _row(date_="05.03.2026"))).transactions
    assert tx.booked_date == date(2026, 3, 5)


def test_a_line_of_blank_cells_is_skipped_without_a_count(tmp_path):
    path = _file(tmp_path, _row())
    path.write_text(path.read_text(encoding="utf-8-sig") + '"","","","","","","","","","","",""\n'
                    + ",,,,,,,,,,,\n", encoding="utf-8-sig")
    result = dkb.parse(path)
    assert (len(result.transactions), result.skipped) == (1, ())


def test_a_footer_line_with_text_is_malformed(tmp_path):
    path = _file(tmp_path, _row())
    path.write_text(path.read_text(encoding="utf-8-sig") + '"Kontostand","1.000,00 €"\n', encoding="utf-8-sig")
    assert [s.reason for s in dkb.parse(path).skipped] == ["malformed"]


@pytest.mark.parametrize("cell, expected", [
    (OWN_IBAN, OWN_IBAN),
    ("DE44 5001 0517 5407 3249 31", OWN_IBAN),
    (f"{OWN_IBAN} Haupt", OWN_IBAN),                       # a word after the IBAN
    ("DE44 5001 0517 5407 3249 31 Haupt", OWN_IBAN),
    ("BE68 5390 0754 7034 EUR", "BE68539007547034"),       # a currency code after a short IBAN
    ("BE68 5390 0754 7034 Haus", "BE68539007547034"),
    (f"X{OWN_IBAN}", None),                                # a letter before the match
    ("1" + OWN_IBAN, None),
    ("DE44 5001 0517 5407 3249 32", None),                 # a wrong check digit
])
def test_the_iban_search_stops_at_the_iban_and_needs_a_clean_left_edge(tmp_path, cell, expected):
    (tx,) = dkb.parse(_file(tmp_path, _row(), above=[_line(("Girokonto", cell))])).transactions
    assert tx.account_iban == expected
