"""Build dist/, the static site of the phone page.

usage: python3 tools/build.py [--out DIR] [--runtime DIR] [--commit ID]

dist/ holds the page (web/), the icons and the licence texts.
It also holds app.zip with the fuck package, the glue and the sample files.
The Pyodide runtime sits in py/. The page serves every file from its own origin.

The runtime comes from one pinned npm tarball. The build checks its
sha256 against PYODIDE_SHA256 and stops on a mismatch.
--runtime DIR copies the runtime files from a local folder instead.
Tests and offline builds use it. The folder may also hold a package/ folder.

The build stamps the commit (git rev-parse --short HEAD, or "dev")
into the pages and into the cache name of the service worker.
The same input gives the same output.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PYODIDE_URL = "https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz"
PYODIDE_SHA256 = "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb"
# One sha256 per runtime file. Both the download and --runtime must match.
RUNTIME_SHA256 = {
    "pyodide.js": "d4e1e0f06c29162eadf0c3f323c746884242b257d1faa94760442a4ac929e9a1",
    "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
    "pyodide-lock.json": "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
}
# The files that one page load requests. pyodide.js loads pyodide.asm.mjs.
RUNTIME_FILES = ("pyodide.js", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
# The page counts the bytes of these files for its progress bar. The loader imports the others as code.
COUNTED_FILES = ("pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")

PAGES = ("index.html", "impressum.html", "datenschutz.html")
WEB_FILES = (*PAGES, "app.js", "app.css", "sw.js", "manifest.webmanifest", "sources.json", "icon.svg")
ICON_SIZES = (180, 192, 512)
LICENSE_FILES = ("MPL-2.0.txt", "PSF-LICENSE.txt")  # In web/licenses/. The Pyodide release ships no licence text.
NO_PRECACHE = {"sw.js", "LICENSE", "NOTICE", *(f"licenses/{n}" for n in LICENSE_FILES)}
ZIP_DATE = (2026, 1, 1, 0, 0, 0)  # A fixed date keeps the ZIP the same on every build.

NOTICE = """\
This site bundles the Pyodide runtime and the Python standard library.

Pyodide
  Licence: MPL-2.0 (https://www.mozilla.org/MPL/2.0/)
  Source: https://github.com/pyodide/pyodide
  Release: https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz

Python
  Licence: PSF License Agreement (https://docs.python.org/3/license.html)
  Source: https://github.com/python/cpython

The project itself is under GPL-3.0. See the file LICENSE.
The texts of the MPL-2.0 and the PSF licence are in the folder licenses/.
"""


def verify(data: bytes, expected: str) -> None:
    """Stop the build when the download does not match the pinned hash."""
    found = hashlib.sha256(data).hexdigest()
    if found != expected:
        raise SystemExit(f"build: the runtime download has sha256 {found}. The pin is {expected}. Nothing was built.")


def verify_files(files: dict[str, bytes], hashes: dict[str, str]) -> None:
    """Stop the build when a runtime file differs from its pinned hash."""
    for name, data in files.items():
        found = hashlib.sha256(data).hexdigest()
        if found != hashes[name]:
            raise SystemExit(f"build: {name} has sha256 {found}. The pin is {hashes[name]}. Nothing was built.")


def fetch_runtime() -> dict[str, bytes]:
    """The runtime files from the pinned tarball."""
    with urllib.request.urlopen(PYODIDE_URL, timeout=120) as response:
        data = response.read()
    verify(data, PYODIDE_SHA256)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {name: tar.extractfile(f"package/{name}").read() for name in RUNTIME_FILES}


def local_runtime(folder: Path) -> dict[str, bytes]:
    """The runtime files from a local folder, or from its package/ folder."""
    base = folder / "package" if (folder / "package").is_dir() else folder
    missing = [name for name in RUNTIME_FILES if not (base / name).is_file()]
    if missing:
        raise SystemExit(f"build: {base} lacks {', '.join(missing)}.")
    return {name: (base / name).read_bytes() for name in RUNTIME_FILES}


def commit_id() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
        return out.stdout.strip() or "dev"
    except (OSError, subprocess.CalledProcessError):
        return "dev"


def app_zip(commit: str) -> bytes:
    """The package, the glue, the samples and the commit stamp in one ZIP, in a fixed order."""
    members: dict[str, bytes] = {}
    for f in sorted((ROOT / "fuck").rglob("*.py")):
        if "__pycache__" not in f.parts:
            members[f.relative_to(ROOT).as_posix()] = f.read_bytes()
    members["BUILD"] = commit.encode()
    members["glue.py"] = (ROOT / "web" / "glue.py").read_bytes()
    for f in sorted((ROOT / "tests" / "fixtures").iterdir()):
        if f.is_file():
            members[f"samples/{f.name}"] = f.read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buffer.getvalue()


def png(size: int) -> bytes:
    """The icon as a PNG: a blue square with three white bars. Stdlib only."""
    blue, white = (10, 102, 216, 255), (255, 255, 255, 255)
    unit = size / 512
    bars = [(round(x * unit), round(y * unit), round((x + 72) * unit), round(408 * unit))
            for x, y in ((104, 288), (220, 208), (336, 104))]
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter type: none
        for x in range(size):
            inside = any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in bars)
            rows += bytes(white if inside else blue)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


def build(out: Path, runtime_dir: Path | None = None, commit: str | None = None,
          hashes: dict[str, str] | None = None) -> None:
    """Write the whole site into out. An existing out folder is replaced."""
    runtime = local_runtime(runtime_dir) if runtime_dir else fetch_runtime()
    verify_files(runtime, hashes or RUNTIME_SHA256)
    commit = commit or commit_id()
    stamps = {"__BUILD__": commit, "__RUNTIME_BYTES__": str(sum(len(runtime[n]) for n in COUNTED_FILES))}
    if out.exists():
        shutil.rmtree(out)
    (out / "py").mkdir(parents=True)
    for name, data in runtime.items():
        (out / "py" / name).write_bytes(data)
    for name in WEB_FILES:
        text = (ROOT / "web" / name).read_text(encoding="utf-8")
        for key, value in stamps.items():
            text = text.replace(key, value)
        (out / name).write_text(text, encoding="utf-8")
    (out / "app.zip").write_bytes(app_zip(commit))
    (out / "licenses").mkdir()
    for name in LICENSE_FILES:
        shutil.copyfile(ROOT / "web" / "licenses" / name, out / "licenses" / name)
    for size in ICON_SIZES:
        (out / f"icon-{size}.png").write_bytes(png(size))
    shutil.copyfile(ROOT / "LICENSE", out / "LICENSE")
    (out / "NOTICE").write_text(NOTICE, encoding="utf-8")
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    precache = ["./"] + [name for name in files if name not in NO_PRECACHE]
    worker = (out / "sw.js").read_text(encoding="utf-8")
    (out / "sw.js").write_text(worker.replace("/*PRECACHE*/", ", ".join(json.dumps(n) for n in precache)), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build dist/, the static site of the phone page.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--runtime", type=Path, help="a local folder with the runtime files, in place of the download")
    parser.add_argument("--commit", help="the commit stamp, in place of git rev-parse")
    args = parser.parse_args()
    build(args.out, args.runtime, args.commit)
    print(f"built {args.out}")
