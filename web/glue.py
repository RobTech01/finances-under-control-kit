"""Glue between the phone page and the fuck package.

Pyodide runs this file in the browser. Pytest runs it natively.
Each function takes plain values and returns plain lists, dicts and strings.
The page turns them into JSON.
The functions call the same code as the command line.
So the guide on the page and the audit cannot disagree.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path, PurePosixPath

from fuck import dialects, view
from fuck.audit import EXPORT_SUFFIXES, InputError, audit, file_facts, months_between
from fuck.detect import MIN_MONTHS
from fuck.normalize import TYPED_SOURCES
from fuck.report import plural, render, too_short

MAX_MEMBER = 64 * 1024 * 1024  # Bytes of one ZIP member after unpacking.
MAX_GAP = 31  # Days without a row between two files of one source, before the page asks.
MAX_TOTAL = 256 * 1024 * 1024  # Bytes of all members of one ZIP after unpacking.
OFFICE = {"[Content_Types].xml", "mimetype"}  # An .xlsx or .ods is a ZIP that holds one of these.


def _free(folder: Path, name: str) -> Path:
    """A path in folder that no file uses yet. A second "a.csv" becomes "a-2.csv"."""
    target, n = folder / name, 1
    while target.exists():
        n += 1
        target = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
    return target


def unpack(path: str) -> dict:
    """Return the paths to read and the names of the members that were skipped.

    A ZIP gives its CSV and XML members, written beside the ZIP.
    A member keeps only its base name, so no member can leave the folder.
    A member over the size limits is skipped.
    The declared size decides before any byte is read, and a false size fails the checksum.
    Any other file gives itself, and so does a spreadsheet.
    """
    source = Path(path)
    if not zipfile.is_zipfile(source):
        return {"paths": [path], "skipped": []}
    out, skipped, total = [], [], 0
    with zipfile.ZipFile(source) as zf:
        if OFFICE & set(zf.namelist()):
            return {"paths": [path], "skipped": []}
        for info in zf.infolist():
            name = PurePosixPath(info.filename.replace("\\", "/")).name
            if info.is_dir() or not name or name.startswith(".") or Path(name).suffix.lower() not in EXPORT_SUFFIXES:
                continue
            if info.file_size > MAX_MEMBER or total + info.file_size > MAX_TOTAL:
                skipped.append(name)
                continue
            total += info.file_size
            with zf.open(info) as member:
                data = member.read(MAX_MEMBER)  # The limit bounds the memory, whatever the header says.
            target = _free(source.parent, name)
            target.write_bytes(data)
            out.append(str(target))
    source.unlink()  # The ZIP is no longer needed. Its members are the files to read.
    return {"paths": out, "skipped": skipped}


def _refuse(path: Path, cause: str, report: str = "") -> dict:
    return {"ok": False, "message": f"{path.name} {cause}", "report": report}


def inspect(path: str) -> dict:
    """What the audit finds in one file, or why it cannot read the file."""
    p = Path(path)
    try:
        result = dialects.parse_file(p)
    except dialects.UnknownDialectError:
        with open(p, "rb") as fh:
            sample = fh.read(dialects.SNIFF_BYTES)
        return _refuse(p, "has no known export format.", dialects.format_report(sample))
    except UnicodeDecodeError:
        return _refuse(p, "is not UTF-8 text.")
    except ET.ParseError:
        return _refuse(p, "is not valid XML.")
    except OSError as e:
        return _refuse(p, f"cannot be read: {e.strerror}.")
    facts = file_facts(p.name, result)
    return {
        "ok": True,
        "format": dialects.REGISTRY[facts.dialect].INFO.label,
        "key": facts.dialect,
        "accounts": list(facts.accounts),
        "first": facts.first.isoformat() if facts.first else None,
        "last": facts.last.isoformat() if facts.last else None,
        "rows": facts.rows,
        "skipped": sum(facts.skipped.values()),
        "notes": list(facts.notes),
    }


def check(inspections: list[dict], ticked_keys: list[str]) -> list[str]:
    """Warnings to show before a run. Each one is a short sentence with the next step."""
    found = [i for i in inspections if i.get("ok")]
    have = {i["key"] for i in found}
    warnings = [f"No file for {dialects.REGISTRY[k].INFO.label} yet. Add one or untick it."
                for k in ticked_keys if k not in have]
    spans: dict[str, list[tuple[date, date]]] = defaultdict(list)
    for i in found:
        if i["first"]:  # The pockets of a wallet are one source. At a bank, each account is one.
            for source in [i["key"]] if i["key"] in TYPED_SOURCES else i["accounts"]:
                spans[source].append((date.fromisoformat(i["first"]), date.fromisoformat(i["last"])))
    for files in spans.values():  # One source covers one period with all its files, so a hole needs a warning.
        files.sort()
        end = files[0][1]
        for start, stop in files[1:]:
            if (start - end).days > MAX_GAP:
                warnings.append(f"One source has no rows from {end} to {start}. Check that no export is missing.")
            end = max(end, stop)
    if spans:
        first = max(files[0][0] for files in spans.values())
        last = min(max(stop for _, stop in files) for files in spans.values())
        if first > last:
            warnings.append("The files share no dates. Export the same period from each source.")
        elif too_short(months_between(first, last)):
            warnings.append(f"The files share {plural((last - first).days + 1, 'day')}. Export at least {MIN_MONTHS} months.")
    return warnings


def run(paths: list[str]) -> dict:
    """Run the audit. Give the page and the text, or a message with the files at fault."""
    try:
        result = audit([Path(p) for p in paths])
    except InputError as e:
        return {"ok": False, "message": f"Cannot read {plural(len(e.failures), 'file')}. No page printed.",
                "files": list(e.failures)}
    if result.rows == 0:
        return {"ok": False, "message": f"No transactions found in {plural(len(result.files), 'file')}.", "files": []}
    return {"ok": True, "html": view.html(result), "text": render(result)}
