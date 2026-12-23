"""An unrecognised file yields a report with every value masked.

The report keeps what a new format needs (the header line, the shape of
each value, XML element names) and no value from the file.
"""

import pytest

from fuck import dialects

_CSV = (
    '"Kontoinhaber";"Erika Muster"\n'
    '"Konto";"DE89370400440532013000"\n'
    "\n"
    "Buchungstag;Empfaenger;Verwendungszweck;Betrag (EUR);Waehrung\n"
    "01.02.2026;Mustershop GmbH;Rechnung 4711;-12,34;EUR\n"
)


def _report(tmp_path, text, name="mystery.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    with pytest.raises(dialects.UnknownDialectError) as exc_info:
        dialects.parse_file(path)
    return str(exc_info.value)


def test_header_line_is_kept_and_every_value_is_masked(tmp_path):
    message = _report(tmp_path, _CSV)
    assert message.startswith(
        "Unrecognized format for mystery.csv. Format report (values masked, read it before you share it):\n")
    report = message.split("\n", 1)[1]
    assert report.splitlines() == [
        '"aaaaaaaaaaaa";"aaaaa aaaaaa"',
        '"aaaaa";"aa99999999999999999999"',
        "",
        "Buchungstag;Empfaenger;Verwendungszweck;Betrag (EUR);Waehrung",
        "99.99.9999;aaaaaaaaaa aaaa;aaaaaaaa 9999;-99,99;aaa",
    ]


def test_a_narrow_text_line_is_masked_and_never_taken_as_the_header(tmp_path):
    report = _report(tmp_path, "Name;Ort;Zweck\nErika;Berlin;Miete 3\n").split("\n", 1)[1]
    assert report.splitlines() == ["aaaa;aaa;aaaaa", "aaaaa;aaaaaa;aaaaa 9"]


def test_xml_keeps_element_names_and_masks_their_text(tmp_path):
    xml = '<?xml version="1.0"?>\n<Doc xmlns="urn:x:y"><Nm>Erika Muster</Nm><Amt Ccy="EUR">12.34</Amt></Doc>\n'
    report = _report(tmp_path, xml, "other.xml").split("\n", 1)[1]
    assert report.splitlines() == [
        '<?xml version="1.0"?>',
        '<Doc xmlns="urn:x:y"><Nm>aaaaa aaaaaa</Nm><Amt Ccy="EUR">99.99</Amt></Doc>',
    ]


def test_report_is_capped_in_lines_and_characters(tmp_path):
    message = _report(tmp_path, "x;1\n" * 500)
    report = message.split("\n", 1)[1]
    assert len(report.splitlines()) == dialects.PREVIEW_LINES
    long_line = _report(tmp_path, "9" * 5000, "long.csv").split("\n", 1)[1]
    assert long_line == "9" * dialects.PREVIEW_CHARS + " [truncated]"


def test_a_bom_does_not_show_in_the_report():
    from fuck.dialects import format_report
    sample = "\ufeff" + '"a","b","c","d","e"\n1,2,3,4,5\n'
    assert format_report(sample.encode("utf-8")).startswith('"a","b","c","d","e"')


def test_a_binary_file_is_unrecognised_and_never_a_crash(tmp_path):
    """Python 3.10 raises csv.Error on a NUL byte. A sniff must answer no."""
    blob = b"PK\x03\x04\x00\x00\x00\x00" + bytes(range(256)) * 4
    assert dialects.sniff(blob) is None
    path = tmp_path / "photo.zip"
    path.write_bytes(blob)
    with pytest.raises(dialects.UnknownDialectError):
        dialects.parse_file(path)


def test_lines_above_the_header_are_masked_even_when_they_look_like_text_fields(tmp_path):
    """An account holder line has no digit and may end in a delimiter.
    Only a wide line that the data rows follow counts as the header."""
    text = ('"Kontoinhaber:";"Erika Muster";\n'
            '"Bank";"Testbank";"Filiale Nord";\n'
            "Buchungstag;Empfaenger;Verwendungszweck;Betrag;Waehrung\n"
            "01.02.2026;Mustershop GmbH;Rechnung;-12,34;EUR\n")
    report = _report(tmp_path, text).split("\n", 1)[1]
    assert report.splitlines() == [
        '"aaaaaaaaaaaa:";"aaaaa aaaaaa";',
        '"aaaa";"aaaaaaaa";"aaaaaaa aaaa";',
        "Buchungstag;Empfaenger;Verwendungszweck;Betrag;Waehrung",
        "99.99.9999;aaaaaaaaaa aaaa;aaaaaaaa;-99,99;aaa",
    ]


def test_a_wide_text_line_with_no_data_row_after_it_is_masked(tmp_path):
    text = "Name;Ort;Strasse;Land;Beruf\nNur;eine;Zeile\n"
    report = _report(tmp_path, text).split("\n", 1)[1]
    assert report.splitlines() == ["aaaa;aaa;aaaaaaa;aaaa;aaaaa", "aaa;aaaa;aaaaa"]


@pytest.mark.parametrize("line,masked", [
    ("<ACCTID>DE89370400440532013000", "<ACCTID>aa99999999999999999999"),   # OFX closes no tag
    ("<Nm>Erika", "<Nm>aaaaa"),                                             # the text runs on
    ('<Acct owner="Erika Muster" Ccy="EUR"/>', '<Acct owner="aaaaa aaaaaa" Ccy="EUR"/>'),
    ("<Nm>Erika</Nm> Muster", "<Nm>aaaaa</Nm> aaaaaa"),
    ("<NAME>Erika <erika.muster@web.de>", "<NAME>aaaaa <aaaaa.aaaaaa@aaa.aa>"),
    ("<![CDATA[Erika]]>", "<![aaaaa[aaaaa]]>"),
    ('<Doc xmlns="urn:x:camt.053" id="DE89"', '<Doc xmlns="urn:x:camt.053" id="aa99"'),  # the tag runs on
])
def test_markup_keeps_names_and_schema_but_no_value(line, masked):
    assert dialects.format_report(line.encode("utf-8")) == masked
