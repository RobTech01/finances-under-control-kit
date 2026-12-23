"""The glue that the phone page calls: unpack, inspect, check, run and the sources file."""

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from fuck import dialects, report
from fuck.audit import audit

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
_spec = importlib.util.spec_from_file_location("glue", ROOT / "web" / "glue.py")
glue = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(glue)


def _zip(path, members):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_unpack_returns_a_plain_file_as_it_is(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text("x")
    assert glue.unpack(str(f)) == {"paths": [str(f)], "skipped": []}


def test_unpack_extracts_only_csv_and_xml_beside_the_zip(tmp_path):
    z = _zip(tmp_path / "bank.zip", {"a.CSV": "1", "dir/b.xml": "2", "c.pdf": "3", "d/": "", ".hidden.csv": "4"})
    out = glue.unpack(str(z))["paths"]
    assert sorted(Path(p).name for p in out) == ["a.CSV", "b.xml"]
    assert all(Path(p).parent == tmp_path for p in out)


def test_unpack_keeps_every_member_with_the_same_name(tmp_path):
    z = _zip(tmp_path / "bank.zip", {"x/a.csv": "1", "y/a.csv": "2"})
    out = glue.unpack(str(z))["paths"]
    assert len(set(out)) == 2
    assert sorted(Path(p).read_text() for p in out) == ["1", "2"]


def test_unpack_blocks_path_traversal(tmp_path):
    sub = tmp_path / "in"
    sub.mkdir()
    z = _zip(sub / "bank.zip", {"../../evil.csv": "x", "/abs/evil2.csv": "x", "..\\evil3.csv": "x"})
    out = glue.unpack(str(z))["paths"]
    assert {Path(p).parent for p in out} == {sub}
    assert not (tmp_path / "evil.csv").exists()


def test_unpack_skips_a_member_over_the_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(glue, "MAX_MEMBER", 10)
    z = _zip(tmp_path / "bank.zip", {"big.csv": "x" * 11, "ok.csv": "x" * 10})
    out = glue.unpack(str(z))
    assert [Path(p).name for p in out["paths"]] == ["ok.csv"]
    assert out["skipped"] == ["big.csv"]
    assert not (tmp_path / "big.csv").exists()


def test_unpack_checks_the_declared_size_before_it_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(glue, "MAX_MEMBER", 1000)
    z = _zip(tmp_path / "bank.zip", {"zeros.csv": "0" * 5000})
    opened = []
    real = zipfile.ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, *a, **k: opened.append(a) or real(self, *a, **k))
    assert glue.unpack(str(z)) == {"paths": [], "skipped": ["zeros.csv"]}
    assert opened == []


def test_unpack_removes_the_zip_after_it_has_unpacked(tmp_path):
    z = _zip(tmp_path / "bank.zip", {"a.csv": "1"})
    glue.unpack(str(z))
    assert not z.exists()


def test_unpack_of_a_zip_without_exports_is_empty(tmp_path):
    assert glue.unpack(str(_zip(tmp_path / "e.zip", {"readme.txt": "x"}))) == {"paths": [], "skipped": []}


def test_inspect_names_the_format_and_the_dates():
    info = glue.inspect(str(FIXTURES / "paypal_activity.csv"))
    assert info["ok"] and info["key"] == "paypal" and info["format"] == "PayPal CSV"
    assert info["rows"] > 0 and info["first"] <= info["last"]
    assert len(info["first"]) == 10 and info["skipped"] >= 0
    assert isinstance(info["accounts"], list) and isinstance(info["notes"], list)
    json.dumps(info)


def test_inspect_agrees_with_the_audit_on_every_fixture():
    for f in sorted(FIXTURES.iterdir()):
        info = glue.inspect(str(f))
        facts = glue.audit([f]).files[0]
        assert info["ok"], f.name
        assert info["key"] == facts.dialect and info["rows"] == facts.rows, f.name
        assert info["format"] == dialects.REGISTRY[info["key"]].INFO.label


def test_inspect_of_an_unknown_file_masks_every_value(tmp_path):
    f = tmp_path / "mystery.csv"
    f.write_text("alpha,beta,gamma\nsecretword,123456,zzz\n")
    info = glue.inspect(str(f))
    assert info["ok"] is False
    assert "mystery.csv" in info["message"] and len(info["message"].split(". ")) == 1
    assert info["report"] == dialects.format_report(f.read_bytes())
    assert "secretword" not in info["report"] and "123456" not in info["report"]


def test_inspect_of_unreadable_files_names_the_file(tmp_path):
    bad = tmp_path / "bin.csv"
    bad.write_bytes(b"\xff\xfe\x00\x01" * 50)
    xml = tmp_path / "broken.xml"
    xml.write_text("<Document><Stmt>")
    for f in (bad, xml):
        info = glue.inspect(str(f))
        assert info["ok"] is False and f.name in info["message"]
        assert isinstance(info["report"], str)


def _fake(key, first, last, *accounts):
    return {"ok": True, "key": key, "first": first, "last": last, "accounts": list(accounts or [key])}


def test_check_names_a_ticked_format_with_no_file():
    warnings = glue.check([_fake("paypal", "2026-01-01", "2026-09-30")], ["paypal", "tr"])
    assert len(warnings) == 1 and "Trade Republic" in warnings[0]


def test_check_warns_when_ranges_do_not_overlap():
    warnings = glue.check([_fake("paypal", "2025-01-01", "2025-06-30"), _fake("tr", "2026-01-01", "2026-09-30")], [])
    assert len(warnings) == 1 and "no dates" in warnings[0]


def test_check_warns_when_the_common_range_is_short():
    warnings = glue.check([_fake("paypal", "2026-01-01", "2026-09-30"), _fake("tr", "2026-08-01", "2026-09-30")], [])
    assert len(warnings) == 1 and "3 months" in warnings[0]


def test_check_joins_a_camt_account_across_files_that_hold_others():
    assert glue.check([_fake("camt", "2025-01-01", "2025-12-31", "Bank 1111", "Bank 2222"),
                       _fake("camt", "2026-01-01", "2026-12-31", "Bank 1111")], []) == []


def test_check_rounds_the_months_like_the_report():
    """One quarter is 2.96 months. The report prints 3.0 and shows every number."""
    assert glue.check([_fake("paypal", "2026-01-01", "2026-03-31")], []) == []
    assert "3 months" in glue.check([_fake("paypal", "2026-01-01", "2026-03-29")], [])[0]


def test_check_uses_the_core_minimum_of_months():
    from fuck.detect import MIN_MONTHS
    assert glue.MIN_MONTHS is MIN_MONTHS


def test_check_is_quiet_for_good_files_and_ignores_failed_inspections():
    good = [_fake("paypal", "2026-01-01", "2026-09-30"), _fake("tr", "2026-02-01", "2026-09-30"),
            {"ok": False, "message": "x", "report": ""}]
    assert glue.check(good, ["paypal", "tr"]) == []


def test_check_warnings_are_short_sentences():
    many = glue.check([_fake("paypal", "2025-01-01", "2025-02-01"), _fake("tr", "2026-01-01", "2026-02-01")], ["camt"])
    assert many and all(len(w.split()) <= 20 for w in many)


def test_run_returns_the_page_and_the_text():
    out = glue.run([str(f) for f in sorted(FIXTURES.iterdir())])
    assert out["ok"] and out["html"].startswith("<!doctype html>") and "audit one-pager" in out["text"]


def test_run_reports_an_unreadable_file(tmp_path):
    f = tmp_path / "junk.csv"
    f.write_text("a,b,c\n1,2,3\n")
    out = glue.run([str(f)])
    assert out["ok"] is False and "cannot read 1 file" in out["message"].lower()
    assert len(out["files"]) == 1 and "junk.csv" in out["files"][0]


def test_run_reports_a_file_without_transactions(tmp_path):
    f = tmp_path / "empty.csv"
    f.write_text(next(iter((FIXTURES / "paypal_activity.csv").read_text(encoding="utf-8-sig").splitlines())) + "\n")
    out = glue.run([str(f)])
    assert out["ok"] is False and "no transactions found in 1 file" in out["message"].lower()


def test_sources_cover_every_registry_key_in_order():
    entries = json.loads((ROOT / "web" / "sources.json").read_text(encoding="utf-8"))
    assert [e["key"] for e in entries] == list(dialects.REGISTRY)
    for e in entries:
        assert e["name"] and e["steps"] and isinstance(e["traps"], list)
        assert isinstance(e["confirmed"], bool)
        assert all(len(s.split()) <= 20 for s in e["steps"] + e["traps"])


def test_check_joins_the_files_of_one_source_before_it_compares():
    """PayPal gives 12 months at most, so the guide asks for a second file."""
    assert glue.check([_fake("paypal", "2025-01-01", "2025-12-31"), _fake("paypal", "2026-01-01", "2026-12-01"),
                       _fake("camt", "2025-01-01", "2026-12-01")], []) == []


@pytest.mark.parametrize("key", ["camt", "dkb", "n26"])
def test_check_keeps_two_bank_accounts_apart(key):
    warnings = glue.check([_fake(key, "2025-01-01", "2025-06-30", "Account 1"),
                           _fake(key, "2025-07-01", "2025-12-31", "Account 2")], [])
    assert len(warnings) == 1 and "no dates" in warnings[0]


def test_check_joins_the_pockets_of_a_wallet():
    assert glue.check([_fake("revolut", "2026-01-01", "2026-09-30", "Revolut Current EUR"),
                       _fake("revolut", "2026-09-01", "2026-09-02", "Revolut Current USD")], []) == []


def test_check_names_a_hole_between_two_files_of_one_source():
    """The audit reads a source as covered from its first to its last day."""
    bank = _fake("camt", "2024-01-01", "2026-12-31")
    files = [_fake("paypal", "2026-01-05", "2026-12-20"), _fake("paypal", "2024-01-03", "2024-12-28"), bank]
    assert glue.check(files, []) == [
        "One source has no rows from 2024-12-28 to 2026-01-05. Check that no export is missing."]
    assert glue.check([*files, _fake("paypal", "2025-01-20", "2025-12-15")], []) == []


@pytest.mark.parametrize("marker", ["[Content_Types].xml", "mimetype"])
def test_a_spreadsheet_is_one_unknown_file_and_not_a_zip_of_exports(tmp_path, marker):
    z = _zip(tmp_path / "statement.xlsx", {marker: "x", "xl/workbook.xml": "<a/>", "xl/styles.xml": "<a/>"})
    assert glue.unpack(str(z)) == {"paths": [str(z)], "skipped": []}
    assert glue.inspect(str(z))["ok"] is False


def test_the_sample_shows_a_healthy_report_with_nothing_to_explain():
    """The sample is the first report a visitor sees, so it shows the tool and not its error handling."""
    paths = sorted(str(p) for p in (ROOT / "web" / "samples").iterdir())
    facts = [glue.inspect(p) for p in paths]
    assert all(f["ok"] and not f["skipped"] and not f["notes"] for f in facts) and glue.check(facts, []) == []
    a = audit([ROOT / "web" / "samples"])
    assert report.issues(a) == 0 and a.months > 11.9 and a.rate_band == "solid" and a.fixed_band == "acceptable"
    assert len(a.ended) == 1 and any(r.was_eur for r in a.fixed) and a.netting.moves and a.payees


def test_the_paypal_guide_says_which_language_the_page_reads():
    entries = json.loads((ROOT / "web" / "sources.json").read_text(encoding="utf-8"))
    assert any("English" in trap for e in entries if e["key"] == "paypal" for trap in e["traps"])
