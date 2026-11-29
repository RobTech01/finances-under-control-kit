"""The build writes dist/ from web/, the fuck package and a pinned runtime."""

import hashlib
import importlib.util
import json
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build", ROOT / "tools" / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


HASHES = {name: hashlib.sha256(name.encode() * 10).hexdigest() for name in build.RUNTIME_FILES}


def _fake_runtime(folder):
    folder.mkdir()
    for name in build.RUNTIME_FILES:
        (folder / name).write_bytes(name.encode() * 10)
    return folder


@pytest.fixture(scope="module")
def dist(tmp_path_factory):
    base = tmp_path_factory.mktemp("build")
    out = base / "dist"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(build, "RUNTIME_SHA256", HASHES)
        build.build(out, _fake_runtime(base / "runtime"), "abc1234")
    return out


def test_dist_holds_the_page_the_runtime_and_the_licences(dist):
    names = {p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file()}
    assert {"index.html", "app.js", "app.css", "sw.js", "manifest.webmanifest", "sources.json", "app.zip",
            "impressum.html", "datenschutz.html", "icon.svg", "icon-180.png", "icon-192.png", "icon-512.png",
            "LICENSE", "NOTICE", "licenses/MPL-2.0.txt", "licenses/PSF-LICENSE.txt"} <= names
    assert {f"py/{n}" for n in build.RUNTIME_FILES} <= names
    assert not any(n.startswith("py/") and n[3:] not in build.RUNTIME_FILES for n in names)


def test_the_commit_is_stamped_into_the_pages_and_the_cache_name(dist):
    for page in build.PAGES:
        text = (dist / page).read_text(encoding="utf-8")
        assert "abc1234" in text and "__BUILD__" not in text and "__FOOTER__" not in text
    text = (dist / "sw.js").read_text()
    assert 'const PREFIX = "fuck-pwa-"' in text and 'const BUILD = "abc1234"' in text and "PREFIX + BUILD" in text


def test_every_page_holds_the_one_footer(dist):
    footer = (ROOT / "web" / "footer.html").read_text(encoding="utf-8").replace("__BUILD__", "abc1234").strip()
    for page in build.PAGES:
        assert footer in (dist / page).read_text(encoding="utf-8")
    assert "mail-link" in footer and "template=problem.yml&amp;build=abc1234" in footer


def test_the_build_stamp_file_holds_the_commit_and_the_hash_of_the_bundle(dist):
    stamp = (dist / "build.txt").read_text()
    assert stamp == f"abc1234 {hashlib.sha256((dist / 'app.zip').read_bytes()).hexdigest()}"


def test_the_runtime_size_is_stamped_for_the_progress_bar(dist):
    total = sum(len(n.encode() * 10) for n in build.COUNTED_FILES)
    assert f'data-runtime-bytes="{total}"' in (dist / "index.html").read_text(encoding="utf-8")


def test_the_precache_list_names_every_file_the_page_uses(dist):
    text = (dist / "sw.js").read_text()
    start = text.index("const PRECACHE = [") + len("const PRECACHE = ")
    listed = json.loads(text[start:text.index("];", start) + 1])
    assert listed[0] == "./"
    files = {p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file()}
    assert "build.txt" in listed
    assert set(listed[1:]) == {n for n in files if n not in {"sw.js", "LICENSE", "NOTICE"} and not n.startswith("licenses/")}


def test_the_app_bundle_holds_the_package_the_glue_and_the_samples(dist):
    with zipfile.ZipFile(dist / "app.zip") as zf:
        names = set(zf.namelist())
    assert zipfile.ZipFile(dist / "app.zip").read("BUILD") == b"abc1234"
    assert {"glue.py", "fuck/__main__.py", "fuck/dialects/paypal.py", "samples/paypal_activity.csv"} <= names
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
    assert {n for n in names if n.startswith("samples/")} == {
        f"samples/{f.name}" for f in (ROOT / "tests" / "fixtures").iterdir()}


def test_the_bundle_is_the_same_on_every_build(tmp_path, dist, monkeypatch):
    monkeypatch.setattr(build, "RUNTIME_SHA256", HASHES)
    build.build(tmp_path / "again", _fake_runtime(tmp_path / "rt"), "abc1234")
    assert (tmp_path / "again" / "app.zip").read_bytes() == (dist / "app.zip").read_bytes()


def test_dist_holds_the_three_licence_texts(dist):
    assert "GNU GENERAL PUBLIC LICENSE" in (dist / "LICENSE").read_text()
    assert "Mozilla Public License Version 2.0" in (dist / "licenses" / "MPL-2.0.txt").read_text()
    psf = (dist / "licenses" / "PSF-LICENSE.txt").read_text()
    assert "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" in psf
    assert all(t.startswith("Source: https://") for t in (
        (dist / "licenses" / "MPL-2.0.txt").read_text(), psf))


def test_the_notice_names_the_runtime_licences(dist):
    notice = (dist / "NOTICE").read_text()
    assert "Pyodide" in notice and "MPL-2.0" in notice and "PSF" in notice and "https://" in notice
    assert (dist / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def _png(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, size = 8, b"", None
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        assert zlib.crc32(kind + body) == struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        if kind == b"IHDR":
            size = struct.unpack(">II", body[:8])
        idat += body if kind == b"IDAT" else b""
        pos += 12 + length
    return size, zlib.decompress(idat)


def test_the_icons_are_valid_png_files_of_the_right_size(dist):
    for n in (180, 192, 512):
        size, raw = _png(dist / f"icon-{n}.png")
        assert size == (n, n) and len(raw) == n * (1 + 4 * n)


def test_the_manifest_points_at_files_that_exist(dist):
    manifest = json.loads((dist / "manifest.webmanifest").read_text())
    assert manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        assert (dist / icon["src"]).is_file()


def test_the_runtime_check_rejects_a_changed_download():
    with pytest.raises(SystemExit):
        build.verify(b"changed", hashlib.sha256(b"original").hexdigest(), "the download")
    build.verify(b"same", hashlib.sha256(b"same").hexdigest(), "the download")


def test_every_runtime_file_has_a_pinned_sha256():
    assert set(build.RUNTIME_SHA256) == set(build.RUNTIME_FILES)
    assert all(len(h) == 64 and int(h, 16) >= 0 for h in build.RUNTIME_SHA256.values())
    assert len(build.PYODIDE_SHA256) == 64 and int(build.PYODIDE_SHA256, 16) >= 0


def test_a_changed_local_runtime_file_stops_the_build_and_names_it(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "RUNTIME_SHA256", HASHES)
    runtime = _fake_runtime(tmp_path / "rt")
    (runtime / "python_stdlib.zip").write_bytes(b"changed")
    with pytest.raises(SystemExit, match="python_stdlib.zip"):
        build.build(tmp_path / "dist", runtime, "x")
    assert not (tmp_path / "dist").exists()


def test_the_pinned_hashes_apply_when_the_caller_names_none(tmp_path):
    runtime = tmp_path / "rt"
    runtime.mkdir()
    for name in build.RUNTIME_FILES:
        (runtime / name).write_bytes(b"not the real file")
    with pytest.raises(SystemExit, match="pyodide.js"):
        build.build(tmp_path / "dist", runtime, "x")
    assert build.PYODIDE_URL.endswith("pyodide-314.0.8.tgz")


def test_a_missing_runtime_file_stops_the_build(tmp_path):
    with pytest.raises(SystemExit):
        build.build(tmp_path / "dist", tmp_path, "x")
