"""Gate for new CSV formats: their rows must take part in transfer netting.

A new bank format may merge only while these tests pass for it.
The files here are invented.
The DKB layout stands for any CSV format that sets account_iban.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

from fuck.audit import audit
from fuck.report import render
from tests.test_dialects_dkb import HEADER, _line, _row

CAMT_IBAN = "DE89370400440532013000"
DKB_IBAN = "DE44500105175407324931"

_CAMT_HEAD = f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt><Rpt>
<Acct><Id><IBAN>{CAMT_IBAN}</IBAN></Id><Svcr><FinInstnId><Nm>Testbank eG</Nm></FinInstnId></Svcr></Acct>
"""
_CAMT_ENTRY = """<Ntry>
<Amt Ccy="EUR">{eur}</Amt><CdtDbtInd>{ind}</CdtDbtInd>
<Sts><Cd>BOOK</Cd></Sts>
<BookgDt><Dt>{day}</Dt></BookgDt>
<AcctSvcrRef>{ref}</AcctSvcrRef>
<NtryDtls><TxDtls><RltdPties>
<{party}><Pty><Nm>{name}</Nm></Pty></{party}><{party}Acct><Id><IBAN>{iban}</IBAN></Id></{party}Acct>
</RltdPties></TxDtls></NtryDtls>
</Ntry>
"""


def _camt(tmp_path, *entries):
    """entries: (EUR, CRDT or DBIT, day, party tag, name, other IBAN)."""
    body = "".join(_CAMT_ENTRY.format(eur=e, ind=i, day=d, ref=f"REF{n}", party=p, name=m, iban=b)
                   for n, (e, i, d, p, m, b) in enumerate(entries))
    path = tmp_path / "giro.xml"
    path.write_text(_CAMT_HEAD + body + "</Rpt></BkToCstmrAcctRpt></Document>\n", encoding="utf-8")
    return path


def _dkb(tmp_path, *rows):
    text = "\n".join([_line(("Girokonto", DKB_IBAN)), "", _line(HEADER), *(_line(r) for r in rows)]) + "\n"
    path = tmp_path / "dkb.csv"
    path.write_text(text, encoding="utf-8-sig")
    return path


_PAY = _row(date_="27.02.26", payer="ARBEITGEBER AG", payee="KONTOINHABER TEST", kind="Eingang", amount="2.000,00")
_SHOP = _row(date_="03.03.26", payee="SYNTH SHOP", amount="-50,00")


def _run(*paths):
    return audit(list(paths), today=date(2026, 10, 4))


def test_a_transfer_present_in_both_files_nets_to_one_pair(tmp_path):
    camt = _camt(tmp_path, ("300.00", "DBIT", "2026-03-05", "Cdtr", "KONTOINHABER TEST", DKB_IBAN))
    dkb = _dkb(tmp_path, _PAY, _SHOP, _row(date_="05.03.26", payer="KONTOINHABER TEST", payee="KONTOINHABER TEST",
                                           kind="Eingang", iban=CAMT_IBAN, amount="300,00"))
    a = _run(camt, dkb)
    assert (a.netting.pairs, a.netting.confirmed, a.netting.one_leg, a.netting.unmatched) == (1, 1, 0, [])
    assert a.netting.moves == {"Testbank 3000 to DKB 4931": Decimal("300.00")}
    # The 300 is neither income nor spending: only pay and the shop count.
    assert a.rate == Decimal(1950) / Decimal(2000)
    assert list(a.streams) == ["arbeitgeber ag"]


def test_a_debit_to_paypal_without_a_paypal_export_gets_the_log_lines(tmp_path):
    dkb = _dkb(tmp_path, _PAY, _row(date_="04.03.26", payee="PayPal Europe S.a.r.l. et Cie S.C.A.",
                                    memo="1234 PP.5678.PP . SYNTH SHOP", amount="-40,00"))
    a = _run(dkb)
    assert a.paypal_spending == Decimal("40.00")
    page = render(a)
    assert "   No PayPal export was given.\n      Bank debits to PayPal (EUR 40.00) count as spending.\n" in page


def test_a_row_that_names_another_exported_account_is_an_own_account_transfer(tmp_path):
    camt = _camt(tmp_path, ("10.00", "DBIT", "2026-03-01", "Cdtr", "SYNTH SHOP", "DE02120300000000202051"))
    dkb = _dkb(tmp_path, _PAY, _SHOP, _row(date_="10.03.26", payee="KONTOINHABER TEST", iban=CAMT_IBAN,
                                           amount="-120,00"))
    a = _run(camt, dkb)
    assert (a.netting.pairs, a.netting.one_leg, a.netting.unmatched) == (0, 1, [])
    assert a.netting.moves == {"DKB 4931 to Testbank 3000": Decimal("120.00")}
    assert a.rate == Decimal(1940) / Decimal(2000)  # 120 is no spending, 10 and 50 are


def test_a_dkb_file_shows_the_unchecked_log_line(tmp_path):
    page = render(_run(_dkb(tmp_path, _PAY)))
    assert "(dkb)\n     DKB 4931, 2026-02-27 to 2026-02-27\n     1 row, 0 skipped\n" \
           "     not yet checked on a real file\n" in page


_NO_ACCOUNT = ("     This file names no account number. The tool may miss\n"
               "     transfers between this account and your other accounts.\n")


def test_a_file_without_its_account_number_says_that_transfers_stay_unseen(tmp_path):
    """Own-account transfers are found by account number. Without it the rows
    count as income or spending, so the page must say so for that file."""
    from tests.test_dialects_dkb import _file
    blind = _file(tmp_path, _PAY, above=[_line(("Girokonto", ""))])
    assert _NO_ACCOUNT in render(_run(blind))


def test_the_account_number_line_stays_away_from_files_that_do_not_need_it(tmp_path):
    assert _NO_ACCOUNT not in render(_run(_dkb(tmp_path, _PAY)))  # the file names its account
    # Revolut, Trade Republic and PayPal files name no account number,
    # but their transfer rows are found by booking type.
    shared = audit([Path(__file__).parent / "fixtures"], today=date(2026, 10, 4))
    assert "names no account number" not in render(shared)


def _n26(tmp_path, *rows):
    header = ("Datum", "Empfänger", "Kontonummer", "Transaktionstyp", "Verwendungszweck", "Kategorie",
              "Betrag (EUR)", "Betrag (Fremdwährung)", "Fremdwährung", "Wechselkurs")
    path = tmp_path / "n26.csv"
    path.write_text("\n".join(_line(r) for r in (header, *rows)) + "\n", encoding="utf-8")
    return path


def _n26_row(day, payee, iban, amount):
    return (day, payee, iban, "Outgoing Transfer", "", "Transfer", amount, "", "", "")


def test_an_n26_row_naming_an_exported_account_is_an_own_account_transfer(tmp_path):
    camt = _camt(tmp_path, ("10.00", "DBIT", "2026-03-01", "Cdtr", "SYNTH SHOP", "DE02120300000000202051"))
    dkb = _dkb(tmp_path, _PAY)
    n26 = _n26(tmp_path, _n26_row("2026-03-02", "KONTOINHABER TEST", CAMT_IBAN, "-120.00"),
               _n26_row("2026-03-03", "KONTOINHABER TEST", DKB_IBAN, "-80.00"),
               _n26_row("2026-03-04", "SYNTH SHOP", "DE02120300000000202051", "-30.00"))
    a = _run(camt, dkb, n26)
    assert a.netting.moves == {"N26 to Testbank 3000": Decimal("120.00"), "N26 to DKB 4931": Decimal("80.00")}
    assert (a.netting.pairs, a.netting.one_leg, a.netting.unmatched) == (0, 2, [])
    assert a.rate == Decimal(1960) / Decimal(2000)  # only the 10 and the 30 are spending


_NO_REVOLUT = ("   No Revolut export was given.\n"
               "      Payments to Revolut (EUR 250.00) count as spending.\n")


def test_payments_to_a_format_with_no_file_name_the_missing_export(tmp_path):
    """A format may carry a hint word. A payee with that word, and no file
    of that format, proves that an export is missing."""
    camt = _camt(tmp_path,
                 ("200.00", "DBIT", "2026-03-02", "Cdtr", "Revolut**1234 Dublin", "DE02120300000000202051"),
                 ("50.00", "DBIT", "2026-03-09", "Cdtr", "REVOLUT TOP-UP", "DE02120300000000202051"),
                 ("30.00", "DBIT", "2026-03-10", "Cdtr", "SYNTH SHOP", "DE02120300000000202051"))
    assert _NO_REVOLUT in render(_run(camt))


def test_no_hint_line_without_such_a_payment_or_with_the_file_present(tmp_path):
    camt = _camt(tmp_path, ("30.00", "DBIT", "2026-03-10", "Cdtr", "SYNTH SHOP", "DE02120300000000202051"))
    assert "No Revolut export" not in render(_run(camt))
    shared = audit([Path(__file__).parent / "fixtures"], today=date(2026, 10, 4))
    assert "No Revolut export" not in render(shared)  # the Revolut files are there


def test_the_hint_matches_a_whole_word_and_never_a_paypal_payment_twice(tmp_path):
    camt = _camt(tmp_path,
                 ("40.00", "DBIT", "2026-03-02", "Cdtr", "REVOLUTION BAR", "DE02120300000000202051"),
                 ("25.00", "DBIT", "2026-03-03", "Cdtr", "PayPal Europe Revolut", "DE02120300000000202051"),
                 ("10.00", "DBIT", "2026-03-04", "Cdtr", "Revolut**1234 Dublin", "DE02120300000000202051"))
    page = render(_run(camt))
    assert "      Payments to Revolut (EUR 10.00) count as spending.\n" in page
