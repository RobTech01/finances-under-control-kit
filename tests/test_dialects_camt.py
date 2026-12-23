"""Tests for the camt.052 and camt.053 dialect parser and its registry entry.

Fixture is synthetic, loaded from tests/fixtures/ -- built as
real ISO-8859-1 bytes with a literal Ü (0xDC) in the E2 payee, pinning
the declared-encoding parse path.
"""

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck.audit import audit
from fuck.dialects import camt
from fuck.model import derive_tx_id
from fuck.report import render

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURES_DIR / "camt052_giro.xml"
REVOLUT_FIXTURE = FIXTURES_DIR / "revolut_eur.csv"


def _sample(schema):
    return (b'<?xml version="1.0" encoding="ISO-8859-1"?>'
            b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:' + schema.encode() + b'"></Document>')


@pytest.fixture(scope="module")
def result():
    return camt.parse(FIXTURE)


def _tx_by_raw_amount(result, raw_amount, currency="EUR"):
    return next(
        tx
        for tx in result.transactions
        if tx.raw_amount == raw_amount and tx.currency == currency
    )


@pytest.mark.parametrize("schema", ["camt.052.001.02", "camt.052.001.08", "camt.053.001.02", "camt.053.001.08"])
def test_sniffs_accepts_camt052_and_camt053_in_any_version(schema):
    assert camt.sniffs(_sample(schema)) is True


def test_sniffs_rejects_other_content():
    assert camt.sniffs(_sample("camt.054.001.08")) is False
    assert camt.sniffs(_sample("pain.001.001.03")) is False
    assert camt.sniffs(b'<?xml version="1.0"?><Document xmlns="urn:example:camt.052.001.02"/>') is False
    assert camt.sniffs(REVOLUT_FIXTURE.read_bytes()) is False
    assert camt.sniffs(b"not xml at all, just junk data") is False
    assert camt.sniffs(b"") is False


def test_namespaceless_root_raises_parse_error(tmp_path):
    envelope = tmp_path / "envelope.xml"
    envelope.write_text("<Envelope><Document/></Envelope>", encoding="utf-8")
    with pytest.raises(ET.ParseError):
        camt.parse(envelope)


def test_parse_counts(result):
    assert len(result.transactions) == 7
    assert len(result.skipped) == 5


def test_skip_reasons_exact_set(result):
    reasons = {row.reason for row in result.skipped}
    assert reasons == {"state=PDNG", "malformed", "unsupported=multi-txdtls"}


def test_source_and_account_for_every_transaction(result):
    for tx in result.transactions:
        assert tx.source == "testbank"
        assert tx.account == "Testbank 3000"


def test_e1_lastschrift_dedicated_mandate_and_creditor(result):
    e1 = _tx_by_raw_amount(result, "-12.34")
    assert e1.amount_eur == Decimal("-12.34")
    assert e1.currency == "EUR"
    assert e1.booked_date == date(2026, 1, 5)
    assert e1.payee_raw == "MUSTERSHOP GMBH"
    assert e1.mandate_ref == "MANDATE-XYZ-1"
    assert e1.creditor_id == "DE98ZZZ09999999999"
    assert e1.booking_type == "Lastschrift"
    assert e1.tx_id == derive_tx_id(
        "testbank", "DE89370400440532013000", "2026010500000001000", "2026-01-05", "12.34", "DBIT"
    )


def test_e2_umlaut_payee_and_split_ustrd_memo_fallback(result):
    e2 = _tx_by_raw_amount(result, "-9.99")
    assert e2.amount_eur == Decimal("-9.99")
    assert e2.payee_raw == "MÜLLER VERSICHERUNG AG"
    assert e2.booked_date == date(2026, 1, 12)
    assert e2.memo == (
        "Rechnung 998/2026 MREF: MREF-FALLBACK-77 CRED: DE11ZZZ00000000011"
    )
    assert e2.mandate_ref == "MREF-FALLBACK-77"
    assert e2.creditor_id == "DE11ZZZ00000000011"


def test_e3_dauerauftrag_no_mandate(result):
    e3 = _tx_by_raw_amount(result, "-350.00")
    assert e3.amount_eur == Decimal("-350.00")
    assert e3.booking_type == "Dauerauftrag"
    assert e3.mandate_ref is None


def test_e4_credit_uses_debtor_as_other_party(result):
    e4 = _tx_by_raw_amount(result, "2500.00")
    assert e4.amount_eur == Decimal("2500.00")
    assert e4.payee_raw == "ARBEITGEBER AG"


def test_e5_no_txdtls_falls_back_to_addtlntryinf(result):
    e5 = _tx_by_raw_amount(result, "-4.50")
    assert e5.amount_eur == Decimal("-4.50")
    assert e5.payee_raw == "Abschluss"
    assert e5.memo == ""
    assert e5.mandate_ref is None


def test_e6_non_eur_amount_is_none_and_flagged(result):
    e6 = _tx_by_raw_amount(result, "100.00", currency="USD")
    assert e6.amount_eur is None
    assert e6.currency == "USD"
    assert e6.quality == ("non_eur_unconverted",)
    assert e6.raw_amount == "100.00"


def test_e7_non_eur_debit_and_empty_ustrd_none_text_guard(result):
    # DBIT (not CRDT, unlike E6) so raw_amount's sign is also pinned here;
    # the empty <Ustrd/> sibling's .text is None, exercising the memo
    # join's `u.text or ""` guard rather than assuming every Ustrd has text.
    e7 = _tx_by_raw_amount(result, "-55.00", currency="USD")
    assert e7.amount_eur is None
    assert e7.currency == "USD"
    assert e7.quality == ("non_eur_unconverted",)
    assert e7.raw_amount == "-55.00"
    assert e7.memo == "Invoice USD-2026-0077"


def test_non_finite_amount_is_skipped_malformed(result):
    # Decimal("NaN") parses without raising InvalidOperation, so it needs
    # its own explicit finiteness guard or it becomes a Transaction that
    # poisons sum(amount_eur) and every KPI built on it.
    assert not any(tx.raw_amount == "-NaN" for tx in result.transactions)
    malformed_raw = [row.raw for row in result.skipped if row.reason == "malformed"]
    assert any('Ccy="EUR">NaN<' in raw for raw in malformed_raw)


def test_missing_sts_element_is_skipped_malformed(result):
    malformed_raw = [row.raw for row in result.skipped if row.reason == "malformed"]
    assert any("2026021500000012000" in raw for raw in malformed_raw)


def test_tx_ids_unique_across_fixture(result):
    ids = [tx.tx_id for tx in result.transactions]
    assert len(set(ids)) == 7


def test_account_iban_on_every_transaction(result):
    for tx in result.transactions:
        assert tx.account_iban == "DE89370400440532013000"


def test_debit_counterparty_iban_from_cdtracct(result):
    e1 = _tx_by_raw_amount(result, "-12.34")
    assert e1.counterparty_iban == "DE02120300000000202051"


def test_counterparty_iban_none_without_other_account(result):
    e3 = _tx_by_raw_amount(result, "-350.00")
    assert e3.counterparty_iban is None


_CREDIT_DOC = """<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08">
<BkToCstmrAcctRpt><Rpt>
<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id>
<Svcr><FinInstnId><Nm>Testbank eG</Nm></FinInstnId></Svcr></Acct>
<Ntry>
<Amt Ccy="EUR">20.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>
<Sts><Cd>BOOK</Cd></Sts>
<BookgDt><Dt>2026-06-08</Dt></BookgDt>
<AcctSvcrRef>2026060800000009000</AcctSvcrRef>
<NtryDtls><TxDtls><RltdPties>
<Dbtr><Pty><Nm>Kontoinhaber Test</Nm></Pty></Dbtr>
<DbtrAcct><Id><IBAN>DE44500105175407324931</IBAN></Id></DbtrAcct>
</RltdPties></TxDtls></NtryDtls>
<AddtlNtryInf>Gutschrift</AddtlNtryInf>
</Ntry>
</Rpt></BkToCstmrAcctRpt></Document>
"""


def test_credit_counterparty_iban_from_dbtracct(tmp_path):
    (tx,) = _parse(tmp_path, _CREDIT_DOC).transactions
    assert tx.counterparty_iban == "DE44500105175407324931"
    assert tx.account_iban == "DE89370400440532013000"


_CARD_ENTRY = """<Ntry>
<Amt Ccy="EUR">{eur}</Amt><CdtDbtInd>DBIT</CdtDbtInd>
<Sts><Cd>BOOK</Cd></Sts>
<BookgDt><Dt>{day}</Dt></BookgDt>
<AcctSvcrRef>{ref}</AcctSvcrRef>
<NtryDtls><TxDtls><RltdPties>
<Dbtr><Pty><Nm>Kontoinhaber Test</Nm></Pty></Dbtr>
</RltdPties><RmtInf><Ustrd>{ustrd}</Ustrd></RmtInf></TxDtls></NtryDtls>
<AddtlNtryInf>Lastschrift</AddtlNtryInf>
</Ntry>
"""


def test_card_debit_without_creditor_takes_the_merchant_from_the_reference(tmp_path):
    entries = [
        ("17.10", "2026-08-03", "SYNTHAI *SUBSCR SYNTHAI.COM US USD 20,00 Kurs: 1,17"
                                " Umsatz vom 01.08.2026 Visa Hauptkarte"),
        ("17.35", "2026-09-03", "SYNTHAI *SUBSCR SYNTHAI.COM US USD 20,00 Kurs: 1,15"
                                " Umsatz vom 01.09.2026 Visa Hauptkarte"),
        ("3.90", "2026-09-04", "BAECKEREI SYNTH BERLIN DE EUR 3,90 Umsatz vom 04.09.2026 Visa Hauptkarte"),
        ("9.00", "2026-09-05", "Entgelt Kontofuehrung"),  # no card template: booking text stays
        ("12.50", "2026-09-06", "Rechnung 4711 EUR 12,50 danke"),  # an amount alone is no card
        ("3.20", "2026-09-07", "CAFE SYNTH\n BERLIN DE EUR 3,20 Umsatz vom\n 05.09.2026 Visa Hauptkarte"),
    ]
    text = _doc([_CARD_ENTRY.format(eur=eur, day=day, ref=f"20260900000000{i:05d}", ustrd=ustrd)
                 for i, (eur, day, ustrd) in enumerate(entries)])
    assert [tx.payee_raw for tx in _parse(tmp_path, text).transactions] == [
        "SYNTHAI *SUBSCR SYNTHAI.COM US", "SYNTHAI *SUBSCR SYNTHAI.COM US",
        "BAECKEREI SYNTH BERLIN DE", "Lastschrift", "Lastschrift", "CAFE SYNTH\n BERLIN DE"]


# --- other camt layouts: camt.053, older schema versions, entries without a bank reference ---

def _doc(entries, *, kind="052", version="08", svcr="<Nm>Testbank eG</Nm>"):
    """A minimal synthetic camt document; entries are Ntry XML strings."""
    msg, rpt = ("BkToCstmrAcctRpt", "Rpt") if kind == "052" else ("BkToCstmrStmt", "Stmt")
    servicer = f"<Svcr><FinInstnId>{svcr}</FinInstnId></Svcr>" if svcr else ""
    acct = f"<Acct><Id><IBAN>DE89370400440532013000</IBAN></Id>{servicer}</Acct>"
    ns = f"urn:iso:std:iso:20022:tech:xsd:camt.{kind}.001.{version}"
    return (f'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="{ns}">'
            f"<{msg}><{rpt}>{acct}{''.join(entries)}</{rpt}></{msg}></Document>")


def _ntry(day="<Dt>2026-03-01</Dt>", sts="<Sts><Cd>BOOK</Cd></Sts>", ref="<AcctSvcrRef>R-1</AcctSvcrRef>",
          amt="5.00", ind="DBIT", extra=""):
    return (f'<Ntry><Amt Ccy="EUR">{amt}</Amt><CdtDbtInd>{ind}</CdtDbtInd>{sts}'
            f"<BookgDt>{day}</BookgDt>{ref}{extra}</Ntry>")


def _file(tmp_path, *entries):
    """Write a camt.052 file. entries: (EUR, CRDT or DBIT, day, party tag, name, and maybe the other IBAN)."""
    body = []
    for n, (eur, ind, day, party, name, *iban) in enumerate(entries):
        account = f"<{party}Acct><Id><IBAN>{iban[0]}</IBAN></Id></{party}Acct>" if iban else ""
        body.append(_ntry(f"<Dt>{day}</Dt>", ref=f"<AcctSvcrRef>REF{n}</AcctSvcrRef>", amt=eur, ind=ind, extra=(
            f"<NtryDtls><TxDtls><RltdPties><{party}><Pty><Nm>{name}</Nm></Pty></{party}>{account}"
            "</RltdPties></TxDtls></NtryDtls>")))
    path = tmp_path / "giro.xml"
    path.write_text(_doc(body), encoding="utf-8")
    return path


def _parse(tmp_path, text):
    path = tmp_path / "doc.xml"
    path.write_text(text, encoding="utf-8")
    return camt.parse(path)


def test_camt053_statement_parses(tmp_path):
    entries = [_ntry(ref="<AcctSvcrRef>R-1</AcctSvcrRef>"), _ntry(ref="<AcctSvcrRef>R-2</AcctSvcrRef>")]
    assert len(_parse(tmp_path, _doc(entries, kind="053")).transactions) == 2


def test_flat_status_is_read_and_a_flat_pending_entry_is_skipped(tmp_path):
    entries = [_ntry(sts="<Sts>BOOK</Sts>"),
               _ntry(sts="<Sts>PDNG</Sts>", ref="<AcctSvcrRef>R-2</AcctSvcrRef>")]
    result = _parse(tmp_path, _doc(entries, version="02"))
    assert len(result.transactions) == 1
    assert [row.reason for row in result.skipped] == ["state=PDNG"]


def test_booking_date_may_be_a_date_time(tmp_path):
    (tx,) = _parse(tmp_path, _doc([_ntry(day="<DtTm>2026-03-04T10:15:00</DtTm>")])).transactions
    assert tx.booked_date == date(2026, 3, 4)


def test_identical_entries_without_a_reference_stay_two_rows_with_stable_ids(tmp_path):
    text = _doc([_ntry(ref=""), _ntry(ref="")])
    first = _parse(tmp_path, text).transactions
    again = _parse(tmp_path, text).transactions
    assert len(first) == 2 and first[0].tx_id != first[1].tx_id
    assert [t.tx_id for t in first] == [t.tx_id for t in again]


def test_unknown_message_root_is_reported_by_name(tmp_path):
    text = _doc([]).replace("BkToCstmrAcctRpt", "BkToCstmrSynthMsg")
    with pytest.raises(ET.ParseError, match="BkToCstmrSynthMsg"):
        _parse(tmp_path, text)


_OLD_PARTIES = ("<NtryDtls><TxDtls><RltdPties><Cdtr><Nm>Mustershop</Nm>"
                "<Id><PrvtId><Othr><Id>DE00ZZZ00000000001</Id></Othr></PrvtId></Id></Cdtr>"
                "</RltdPties></TxDtls></NtryDtls>")


def test_old_party_layout_gives_payee_and_creditor_id(tmp_path):
    (tx,) = _parse(tmp_path, _doc([_ntry(extra=_OLD_PARTIES)])).transactions
    assert (tx.payee_raw, tx.creditor_id) == ("Mustershop", "DE00ZZZ00000000001")


def test_booking_type_falls_back_to_the_proprietary_then_the_domain_code(tmp_path):
    prtry = "<BkTxCd><Domn><Cd>PMNT</Cd><Fmly><Cd>RDDT</Cd></Fmly></Domn><Prtry><Cd>SYNTH+1</Cd></Prtry></BkTxCd>"
    domn = "<BkTxCd><Domn><Cd>PMNT</Cd><Fmly><Cd>RDDT</Cd></Fmly></Domn></BkTxCd>"
    first, second, third = _parse(tmp_path, _doc([
        _ntry(ref="<AcctSvcrRef>A</AcctSvcrRef>", extra=prtry),
        _ntry(ref="<AcctSvcrRef>B</AcctSvcrRef>", extra=domn),
        _ntry(ref="<AcctSvcrRef>C</AcctSvcrRef>", extra=domn + "<AddtlNtryInf>Text</AddtlNtryInf>"),
    ])).transactions
    assert (first.booking_type, second.booking_type, third.booking_type) == ("SYNTH+1", "RDDT", "Text")


@pytest.mark.parametrize("svcr, source, account", [
    ("<BIC>TESTDEFFXXX</BIC>", "testdeffxxx", "TESTDEFFXXX 3000"),
    ("<BICFI>TESTDEFFXXX</BICFI>", "testdeffxxx", "TESTDEFFXXX 3000"),
    ("", "camt", "camt"),
])
def test_missing_servicer_name_falls_back_to_the_bic_then_camt(tmp_path, svcr, source, account):
    (tx,) = _parse(tmp_path, _doc([_ntry()], svcr=svcr)).transactions
    assert (tx.source, tx.account) == (source, account)


# --- review fixes: weak references, source collisions, empty messages, text edges, checked layout ---

def test_a_statement_sequence_number_alone_is_no_row_id(tmp_path):
    def stmt(day):
        return _doc([_ntry(day=f"<Dt>{day}-01</Dt>", ref="<NtryRef>1</NtryRef>", amt="5.00"),
                     _ntry(day=f"<Dt>{day}-02</Dt>", ref="<NtryRef>2</NtryRef>", amt="6.00")], kind="053")
    ids = [tx.tx_id for text in (stmt("2026-03"), stmt("2026-04")) for tx in _parse(tmp_path, text).transactions]
    assert len(set(ids)) == 4


@pytest.mark.parametrize("placeholder", ["NONREF", " notprovided ", " "])
def test_placeholder_reference_counts_as_missing(tmp_path, placeholder):
    ref = f"<AcctSvcrRef>{placeholder}</AcctSvcrRef>"
    first, second = _parse(tmp_path, _doc([_ntry(ref=ref, amt="5.00"), _ntry(ref=ref, amt="6.00")])).transactions
    assert first.tx_id != second.tx_id


@pytest.mark.parametrize("name, source", [("PayPal (Europe)", "camt-paypal"), ("Revolut Bank UAB", "camt-revolut"),
                                          ("TR Bank", "camt-tr"), ("Testbank eG", "testbank")])
def test_servicer_name_never_yields_another_dialects_source(tmp_path, name, source):
    (tx,) = _parse(tmp_path, _doc([_ntry()], svcr=f"<Nm>{name}</Nm>")).transactions
    assert tx.source == source


def test_message_without_report_or_statement_is_reported(tmp_path):
    text = ('<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08">'
            "<BkToCstmrStmt><GrpHdr/></BkToCstmrStmt></Document>")
    with pytest.raises(ET.ParseError, match="BkToCstmrStmt"):
        _parse(tmp_path, text)


@pytest.mark.parametrize("svcr", ["<Nm>  </Nm>", "<BIC> </BIC>"])
def test_blank_servicer_falls_back_without_raising(tmp_path, svcr):
    (tx,) = _parse(tmp_path, _doc([_ntry()], svcr=svcr)).transactions
    assert (tx.source, tx.account) == ("camt", "camt")


@pytest.mark.parametrize("stamp", ["\n  2026-03-04T10:15:00", "2026-03-04T23:30:00-05:00"])
def test_date_time_keeps_the_calendar_day_as_written(tmp_path, stamp):
    (tx,) = _parse(tmp_path, _doc([_ntry(day=f"<DtTm>{stamp}</DtTm>")])).transactions
    assert tx.booked_date == date(2026, 3, 4)


def test_only_the_confirmed_layout_counts_as_checked(tmp_path):
    marker = "not yet checked on a real file"
    seen = tmp_path / "seen.xml"
    seen.write_text(_doc([_ntry()], version="08"), encoding="utf-8")
    assert marker not in render(audit([seen], today=date(2026, 10, 4)))
    for kind, version in (("053", "08"), ("052", "02")):
        other = tmp_path / f"other{kind}{version}.xml"
        other.write_text(_doc([_ntry()], kind=kind, version=version), encoding="utf-8")
        assert marker in render(audit([other], today=date(2026, 10, 4)))


def test_overlapping_statements_number_the_same_entry_differently_and_still_dedup(tmp_path):
    entry = dict(day="<Dt>2026-01-10</Dt>", amt="7.00")
    a = tmp_path / "a.xml"
    a.write_text(_doc([_ntry(ref="<NtryRef>1</NtryRef>"), _ntry(ref="<NtryRef>2</NtryRef>", **entry)], kind="053"))
    b = tmp_path / "b.xml"
    b.write_text(_doc([_ntry(ref="<NtryRef>1</NtryRef>", **entry)], kind="053"))
    result = audit([a, b])
    assert (result.rows, result.duplicates) == (2, 1)


def test_the_same_entry_dedups_when_the_amount_drops_a_zero(tmp_path):
    files = []
    for amt in ("12.5", "12.50"):
        files.append(tmp_path / f"{amt}.xml")
        files[-1].write_text(_doc([_ntry(amt=amt), _ntry(amt=amt, ref="")]))
    result = audit(files)
    assert (result.rows, result.duplicates) == (2, 2)


def test_a_filler_reference_never_drops_a_different_entry(tmp_path):
    """Some banks may write one constant value. A reversal may also repeat the reference."""
    same = "<AcctSvcrRef>0</AcctSvcrRef>"
    path = tmp_path / "doc.xml"
    path.write_text(_doc([_ntry(ref=same), _ntry(ref=same, amt="9.00"), _ntry(ref=same, ind="CRDT"),
                          _ntry(ref=same, day="<Dt>2026-03-02</Dt>")]))
    result = audit([path])
    assert (result.rows, result.duplicates) == (4, 0)
