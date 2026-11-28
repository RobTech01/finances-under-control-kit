"""python -m fuck audit --html: flags, exit codes and the file shell; the printed page stays as it was."""

import os
import re
import stat
from datetime import date
from pathlib import Path

import pytest

from fuck import view
from fuck.__main__ import main
from fuck.audit import audit

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = Path(__file__).parent / "golden" / "fixtures_report.txt"


def test_html_writes_the_page_to_the_given_path_with_mode_0600(tmp_path, capsys):
    out = tmp_path / "view.html"
    assert main(["audit", "--html", str(out), str(FIXTURES)]) == 0
    assert capsys.readouterr() == (f"{out}\n", "")
    assert out.read_text(encoding="utf-8") == view.html(audit([FIXTURES]))
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_html_tightens_the_mode_of_an_existing_file(tmp_path):
    out = tmp_path / "view.html"
    out.write_text("old")
    os.chmod(out, 0o644)
    assert main(["audit", str(FIXTURES), "--html", str(out)]) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600 and out.read_text().startswith("<!doctype html>")


def test_bad_file_exits_2_and_empty_folder_exits_1(tmp_path, capsys):
    (tmp_path / "bad.csv").write_text("a,b\n1,2\n")
    assert main(["audit", "--html", str(tmp_path / "o.html"), str(tmp_path)]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("fuck audit: 1 file could not be read. No page printed.\n")
    assert not (tmp_path / "o.html").exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["audit", str(empty)]) == 1
    assert capsys.readouterr() == ("", "no transactions found in 0 files\n")


def test_html_unwritable_path_exits_2_without_a_page(tmp_path, capsys):
    assert main(["audit", "--html", str(tmp_path / "no" / "view.html"), str(FIXTURES)]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith(f"fuck audit: cannot write {tmp_path / 'no' / 'view.html'}: ")


@pytest.mark.parametrize("argv", [[], ["audit"], ["view", "x.csv"], ["audit", "--html"], ["audit", "--html", "x.html"],
                                  ["audit", "--bogus", "x.csv"], ["audit", "--ascii", "x.csv"],
                                  ["audit", "--html", "", "x.csv"]])
def test_usage_errors_exit_2(argv, capsys):
    assert main(argv) == 2
    out, err = capsys.readouterr()
    assert out == "" and "python -m fuck audit [--html OUT] <file-or-folder>..." in err


def test_audit_output_is_still_the_golden_page_apart_from_the_run_date(capsys):
    assert main(["audit", str(FIXTURES)]) == 0
    out = re.sub(r"run \d{4}-\d{2}-\d{2}", f"run {date(2026, 10, 4)}", capsys.readouterr().out)
    assert out == GOLDEN.read_text(encoding="utf-8")


def test_html_refuses_a_symlink_and_leaves_its_target_alone(tmp_path, capsys):
    target = tmp_path / "target.txt"
    target.write_text("keep")
    link = tmp_path / "view.html"
    link.symlink_to(target)
    assert main(["audit", "--html", str(link), str(FIXTURES)]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith(f"fuck audit: cannot write {link}: ")
    assert target.read_text() == "keep"
