"""Build the portable Windows copy: a zip with its own Python, which runs without installing anything.

    python tools/portable/build.py          # writes dist/shab-VERSION-windows-portable.zip

It works on Windows, Linux and macOS, because nothing is compiled: Python comes from its official NuGet
package, and the libraries are the Windows wheels on PyPI, in the versions listed in requirements.txt.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

PYTHON = "3.13.17"
NUGET = f"https://api.nuget.org/v3-flatcontainer/python/{PYTHON}/python.{PYTHON}.nupkg"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DIST = ROOT / "dist"

# Python looks for modules here and nowhere else, so another Python on the computer cannot get in the way.
SEARCH_PATH = "Lib\nDLLs\nLib\\site-packages\nimport site\n"
LONGEST_PATH = 150           # Windows Explorer cannot unpack paths over 260 characters, and the user's folder comes first


def add_python(folder: Path):
    with urllib.request.urlopen(NUGET) as answer:
        package = zipfile.ZipFile(io.BytesIO(answer.read()))
    skip = ("tools/include/", "tools/libs/", "tools/Lib/site-packages/", "tools/Lib/ensurepip/", "tools/Lib/venv/")
    for name in package.namelist():
        if name.startswith("tools/") and not name.startswith(skip) and not name.endswith("/"):
            path = folder / name.removeprefix("tools/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(package.read(name))
    major, minor, _ = PYTHON.split(".")
    (folder / f"python{major}{minor}._pth").write_text(SEARCH_PATH, encoding="utf-8")


def add_packages(folder: Path):
    subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", "install", "--target", folder, "--no-deps",
                    "--no-compile", "--only-binary", ":all:", "--platform", "win_amd64", "--implementation", "cp",
                    "--python-version", PYTHON, "-r", HERE / "requirements.txt"], check=True)
    shutil.rmtree(folder / "bin", ignore_errors=True)  # start scripts with the path of this computer in them
    for tests in [p for p in folder.rglob("tests") if p.is_dir()]:
        shutil.rmtree(tests)
    shutil.copytree(ROOT / "src" / "shab", folder / "shab", ignore=shutil.ignore_patterns("__pycache__"))


def add_cpp_runtime(python: Path):
    """Numba and ecCodes need this Microsoft file, but expect it to be installed. A new computer may not have it."""
    [source] = python.glob("Lib/site-packages/llvmlite.libs/msvcp140*.dll")
    shutil.copy(source, python / "msvcp140.dll")


def add_texts(folder: Path):
    """The start files and the guide, with the line ends that Windows needs."""
    for source in (HERE / "Start dashboard.bat", HERE / "shab.bat", HERE / "READ ME.txt", ROOT / "LICENSE"):
        name = source.name if source.suffix else f"{source.name}.txt"
        (folder / name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\r\n")


def main():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    name = f"shab-{version}-windows-portable"
    work, folder = DIST / "work", DIST / "work" / name
    shutil.rmtree(work, ignore_errors=True)
    folder.mkdir(parents=True)

    add_python(folder / "python")
    add_packages(folder / "python" / "Lib" / "site-packages")
    add_cpp_runtime(folder / "python")
    add_texts(folder)
    shutil.copytree(ROOT / "examples", folder / "examples")
    (folder / "forecasts").mkdir()

    files = sorted(p.relative_to(work) for p in folder.rglob("*"))
    longest = max(files, key=lambda p: len(str(p)))
    if len(str(longest)) > LONGEST_PATH:
        raise SystemExit(f"{longest} is too long for Windows Explorer to unpack.")
    target = DIST / f"{name}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as out:
        for file in files:
            out.write(work / file, file)
    shutil.rmtree(work)
    print(f"wrote {target} ({target.stat().st_size / 1e6:.0f} MB, {len(files)} files, longest path {len(str(longest))})")


if __name__ == "__main__":
    main()
