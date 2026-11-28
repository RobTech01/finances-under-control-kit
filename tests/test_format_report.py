"""An unrecognised file yields a report that is safe to share.

The report keeps what a new format needs (the header line, the shape of
each value, XML element names) and no value from the file.
"""

import pytest

from fuck import dialects

_CSV = (
    '"Kontoinhaber";"Erika Muster"\n'
    '"Konto";"DE89370400440532013000"\n'
    "\n"
    "Buchungstag;Empfaenger;Verwendungszweck;Betrag (EUR)\n"
    "01.02.2026;Mustershop GmbH;Rechnung 4711;-12,34\n"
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
        "Unrecognized format for mystery.csv. Format report (values masked, safe to share):\n")
    report = message.split("\n", 1)[1]
    assert report.splitlines() == [
        '"aaaaaaaaaaaa";"aaaaa aaaaaa"',
        '"aaaaa";"aa99999999999999999999"',
        "",
        "Buchungstag;Empfaenger;Verwendungszweck;Betrag (EUR)",
        "99.99.9999;aaaaaaaaaa aaaa;aaaaaaaa 9999;-99,99",
    ]


def test_no_letter_or_digit_of_a_value_survives(tmp_path):
    report = _report(tmp_path, _CSV).split("\n", 1)[1]
    for value in ("Erika", "Muster", "DE89", "532013000", "Mustershop", "4711", "12,34", "2026"):
        assert value not in report


def test_only_the_first_text_line_with_three_or_more_fields_counts_as_header(tmp_path):
    report = _report(tmp_path, "Name;Ort;Zweck\nErika;Berlin;Miete\n").split("\n", 1)[1]
    assert report.splitlines() == ["Name;Ort;Zweck", "aaaaa;aaaaaa;aaaaa"]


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
    assert format_report("﻿\"a\",\"b\",\"c\"\n1,2,3\n".encode("utf-8")).startswith('"a","b","c"')
