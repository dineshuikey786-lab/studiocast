"""Build a portable, ready-to-run StudioCast for 64-bit Windows — from Linux, macOS or Windows.

Produces  dist/StudioCast-Windows-x64/  (and a .zip of it) containing:

    StudioCast.exe        double-click to start (small launcher)
    runtime/              a private Windows Python 3.11 with every dependency installed
    app/                  the StudioCast source

Nothing is installed on the target PC and it needs no Python. How it works:
  * Windows CPython + its DLLs come from conda-forge (win-64 packages, unpacked directly).
  * Python packages are Windows wheels from PyPI (pip --platform win_amd64).
  * The launcher is a tiny C program, compiled with mingw-w64 when available
    (otherwise StudioCast.bat is used).

Usage:  python packaging/build_portable.py [--no-ai] [--no-zip]
"""
from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "build" / "cache"
CHANNEL = "https://conda.anaconda.org/conda-forge"
PY_VERSION = "3.11"

# Qt parts StudioCast never uses (saves ~300 MB). Patterns match files/dirs inside PySide6/.
QT_STRIP = ["Qt6WebEngine*", "QtWebEngine*", "Qt6Web*", "QtWeb*", "Qt63D*", "Qt3D*", "Qt6Quick3D*", "QtQuick3D*",
            "Qt6Pdf*", "QtPdf*", "Qt6Designer*", "QtDesigner*", "Qt6Charts*", "QtCharts*",
            "Qt6DataVisualization*", "QtDataVisualization*", "Qt6Graphs*", "QtGraphs*", "Qt6Location*",
            "QtLocation*", "Qt6Scxml*", "QtScxml*", "Qt6Sensors*", "QtSensors*", "Qt6SerialPort*", "QtSerialPort*",
            "Qt6SerialBus*", "QtSerialBus*", "Qt6TextToSpeech*", "QtTextToSpeech*", "Qt6VirtualKeyboard*",
            "Qt6Bluetooth*", "QtBluetooth*", "Qt6Nfc*", "QtNfc*", "Qt6RemoteObjects*", "QtRemoteObjects*",
            "Qt6HttpServer*", "QtHttpServer*", "Qt6Positioning*", "QtPositioning*", "Qt6SpatialAudio*",
            "QtSpatialAudio*", "Qt6Help*", "QtHelp*", "designer.exe", "linguist.exe", "assistant.exe",
            "lupdate.exe", "lrelease.exe", "qmlls.exe", "qmlformat.exe", "qmllint.exe", "balsam.exe",
            "QtWebEngineProcess.exe", "balsamui.exe", "examples", "include", "typesystems", "glue", "doc"]
QT_STRIP_DIRS = {"resources": ["qtwebengine*"], "translations": ["qtwebengine*"],
                 "plugins": ["sceneparsers", "renderplugins", "geometryloaders", "designer", "geoservices",
                             "position", "assetimporters", "scxmldatamodel", "sensors", "canbus", "texttospeech",
                             "webview", "sqldrivers", "qmltooling", "renderers", "imageformats/qpdf.dll",
                             "platforminputcontexts/qtvirtualkeyboardplugin.dll"],
                 "qml/QtQuick": ["Scene2D", "Scene3D", "Pdf", "VirtualKeyboard"],
                 "qml/QtGraphs2D": ["*"],
                 "qml": ["Qt3D", "QtQuick3D", "QtWebEngine", "QtWebView", "QtCharts", "QtDataVisualization",
                         "QtGraphs", "QtLocation", "QtPositioning", "QtSensors", "QtScxml", "QtTextToSpeech",
                         "QtRemoteObjects", "QtWebChannel", "QtWebSockets", "QtVirtualKeyboard", "QtBluetooth",
                         "QtNfc", "Qt5Compat"]}


def log(*a):
    print("[build]", *a, flush=True)


def fetch(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log("download", url.rsplit("/", 1)[-1])
    with urllib.request.urlopen(url, timeout=300) as r, open(str(dest) + ".part", "wb") as f:
        shutil.copyfileobj(r, f)
    Path(str(dest) + ".part").rename(dest)
    return dest


# ---------------------------------------------------------------- conda-forge python
def _repodata(subdir: str) -> dict:
    path = fetch(f"{CHANNEL}/{subdir}/repodata.json", CACHE / f"repodata-full-{subdir}.json")
    d = json.loads(path.read_text())
    pk = {**d.get("packages", {}), **d.get("packages.conda", {})}
    return {fn: dict(meta, subdir=subdir) for fn, meta in pk.items()}


def _vkey(v: str):
    from packaging.version import InvalidVersion, Version
    try:
        return (1, Version(v))
    except InvalidVersion:
        return (0, v)


def _matches(version: str, spec: str) -> bool:
    """Conda version spec ('>=3.5.9,<4.0a0', '3.11.*', '1.3.0', '>=1|<0') -> bool."""
    from packaging.specifiers import InvalidSpecifier, SpecifierSet
    from packaging.version import InvalidVersion, Version
    if not spec or spec == "*":
        return True
    try:
        v = Version(version)
    except InvalidVersion:
        return True
    for alt in spec.split("|"):
        parts = []
        for c in alt.split(","):
            c = c.strip()
            if not c:
                continue
            if c[0].isdigit():
                c = ("==" + c) if not c.endswith("*") or c.endswith(".*") else "==" + c[:-1] + ".*"
            elif c.startswith("=") and not c.startswith("=="):
                c = "=" + c + (".*" if not c.endswith("*") else "")
            parts.append(c)
        try:
            if SpecifierSet(",".join(parts), prereleases=True).contains(v, prereleases=True):
                return True
        except InvalidSpecifier:
            return True
    return False


def resolve_python() -> list[tuple[str, dict]]:
    pk = {**_repodata("win-64"), **_repodata("noarch")}
    by_name: dict[str, list] = {}
    for fn, m in pk.items():
        by_name.setdefault(m["name"], []).append((fn, m))

    def best(name: str, spec: str = ""):
        cands = by_name.get(name, [])
        parts = spec.split()
        if name == "python":
            cands = [c for c in cands if c[1]["version"].startswith(PY_VERSION + ".") and "cpython" in c[1]["build"]]
        elif parts:
            cands = [c for c in cands if _matches(c[1]["version"], parts[0])]
            if len(parts) == 2:
                cands = [c for c in cands if c[1]["build"] == parts[1] or parts[1] == "*"]
        if not cands:
            raise RuntimeError(f"conda-forge has no package {name} {spec}")
        # prefer .conda files, newest version, then newest build
        return max(cands, key=lambda c: (_vkey(c[1]["version"]), c[1].get("build_number", 0),
                                         c[0].endswith(".conda")))

    chosen: dict[str, tuple[str, dict]] = {}
    todo = [("python", "")]
    while todo:
        name, spec = todo.pop()
        if name in chosen or name.startswith("__"):
            continue
        fn, meta = best(name, spec)
        chosen[name] = (fn, meta)
        for dep in meta.get("depends", []):
            dname, _, dspec = dep.partition(" ")
            if dname in ("pip", "python_abi") and name == "python":
                continue
            todo.append((dname, dspec))
    return list(chosen.values())


def extract_conda(path: Path, dest: Path) -> None:
    if path.suffix == ".conda":
        import zstandard
        with zipfile.ZipFile(path) as z:
            inner = next(n for n in z.namelist() if n.startswith("pkg-") and n.endswith(".tar.zst"))
            data = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(z.read(inner)))
            with tarfile.open(fileobj=data, mode="r|") as t:
                t.extractall(dest, filter="data") if sys.version_info >= (3, 12) else t.extractall(dest)
    else:
        with tarfile.open(path, "r:bz2") as t:
            t.extractall(dest)
    shutil.rmtree(dest / "info", ignore_errors=True)


def build_runtime(runtime: Path) -> None:
    pkgs = resolve_python()
    log("python runtime:", ", ".join(f"{m['name']} {m['version']}" for _, m in pkgs))
    for fn, meta in pkgs:
        f = fetch(f"{CHANNEL}/{meta['subdir']}/{fn}", CACHE / "conda" / fn)
        extract_conda(f, runtime)
    if not (runtime / "python.exe").exists():
        raise RuntimeError("python.exe missing from runtime")
    # make the conda runtime self-contained: DLLs from Library\bin next to python.exe as well
    for dll in (runtime / "Library" / "bin").glob("*.dll"):
        target = runtime / dll.name
        if not target.exists():
            shutil.copy2(dll, target)


# ---------------------------------------------------------------- wheels
def install_wheels(site: Path, with_ai: bool) -> None:
    reqs = [l.split("#")[0].strip() for l in (ROOT / "requirements.txt").read_text().splitlines()]
    reqs = [r for r in reqs if r]
    if not with_ai:
        reqs = [r for r in reqs if not r.startswith(("faster-whisper", "mediapipe"))]
    else:
        # mediapipe needs opencv-contrib-python, which is a superset: install one OpenCV, not two in one folder
        reqs = ["opencv-contrib-python" + r[len("opencv-python"):] if r.startswith("opencv-python") else r
                for r in reqs]
    log("pip install (win_amd64):", " ".join(reqs))
    # uv evaluates environment markers for the *target* (Windows), unlike pip --platform
    uv = shutil.which("uv")
    if uv is None:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "uv"], check=True)
        uv = shutil.which("uv") or str(Path(sys.executable).with_name("uv"))
    cmd = [uv, "pip", "install", "--target", str(site), "--python-platform", "x86_64-pc-windows-msvc",
           "--python-version", PY_VERSION, "--only-binary", ":all:", *reqs]
    subprocess.run(cmd, check=True)
    strip_qt(site / "PySide6")
    for junk in site.rglob("__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)
    for test_dir in ("tests", "testing"):
        for p in site.glob(f"*/{test_dir}"):
            if p.parent.name in ("numpy", "matplotlib", "pandas"):
                continue  # numpy.testing is imported at runtime
            shutil.rmtree(p, ignore_errors=True)


def strip_qt(qt: Path) -> None:
    if not qt.exists():
        return
    before = _size(qt)
    for pat in QT_STRIP:
        for p in qt.glob(pat):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for sub, pats in QT_STRIP_DIRS.items():
        for pat in pats:
            for p in (qt / sub).glob(pat):
                shutil.rmtree(p) if p.is_dir() else p.unlink()
    log(f"PySide6 trimmed {before // 2**20} MB -> {_size(qt) // 2**20} MB")


def _size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


# ---------------------------------------------------------------- launcher
LAUNCHER_C = r'''
#include <windows.h>
#include <wchar.h>
/* StudioCast.exe: starts runtime\pythonw.exe app\run.py from the folder this exe lives in. */
int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR args, int show) {
    wchar_t dir[MAX_PATH], py[MAX_PATH], cmd[4 * MAX_PATH];
    GetModuleFileNameW(NULL, dir, MAX_PATH);
    wchar_t *slash = wcsrchr(dir, L'\\'); if (slash) *slash = 0;
    swprintf(py, MAX_PATH, L"%ls\\runtime\\pythonw.exe", dir);
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL, L"The runtime folder is missing. Unzip the whole StudioCast folder and try again.",
                    L"StudioCast", MB_ICONERROR);
        return 1;
    }
    swprintf(cmd, 4 * MAX_PATH, L"\"%ls\" \"%ls\\app\\run.py\" %ls", py, dir, args ? args : L"");
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    STARTUPINFOW si = { sizeof(si) }; PROCESS_INFORMATION pi;
    if (!CreateProcessW(py, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        MessageBoxW(NULL, L"Could not start StudioCast (pythonw.exe failed to launch).", L"StudioCast", MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return 0;
}
'''


def make_icon(path: Path) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, 248, 248), radius=56, fill=(124, 92, 255, 255))
    d.rounded_rectangle((44, 70, 212, 178), radius=16, fill=(255, 255, 255, 255))
    d.ellipse((150, 140, 222, 212), fill=(255, 64, 96, 255), outline=(255, 255, 255, 255), width=8)
    img.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def build_launcher(out_dir: Path, work: Path) -> bool:
    gcc, windres = shutil.which("x86_64-w64-mingw32-gcc"), shutil.which("x86_64-w64-mingw32-windres")
    make_icon(out_dir / "app" / "studiocast.ico")
    if not gcc:
        log("mingw-w64 not found: using StudioCast.bat as the launcher")
        return False
    work.mkdir(parents=True, exist_ok=True)
    (work / "launcher.c").write_text(LAUNCHER_C)
    objs = [str(work / "launcher.c")]
    if windres:
        shutil.copy2(out_dir / "app" / "studiocast.ico", work / "studiocast.ico")
        (work / "launcher.rc").write_text('1 ICON "studiocast.ico"\n')
        subprocess.run([windres, "launcher.rc", "-O", "coff", "-o", "launcher.res"], cwd=work, check=True)
        objs.append(str(work / "launcher.res"))
    subprocess.run([gcc, "-O2", "-municode", "-mwindows", "-s", *objs, "-o", str(out_dir / "StudioCast.exe")],
                   check=True)
    return True


# ---------------------------------------------------------------- main
README = """StudioCast for Windows (portable)
================================

Start:   double-click StudioCast.exe   (or StudioCast.bat)

Nothing is installed. To remove StudioCast, delete this folder.
Recordings are saved in  Videos\\StudioCast  in your user folder.
Optional: run "Create shortcuts.bat" to add StudioCast to the Start menu and the desktop.

Hotkeys (work from any app):  Alt+Shift+R start/stop recording,  Alt+Shift+P pause/resume.

If Windows SmartScreen says "Windows protected your PC", click "More info" -> "Run anyway"
(the launcher is not code-signed).

The first time you generate captions the speech model is downloaded once (75 MB - 1.5 GB).
"""

BAT = """@echo off
cd /d "%~dp0"
start "" "%~dp0runtime\\pythonw.exe" "%~dp0app\\run.py"
"""

DEBUG_BAT = """@echo off
REM Starts StudioCast with a console window so error messages are visible.
cd /d "%~dp0"
"%~dp0runtime\\python.exe" "%~dp0app\\run.py"
pause
"""

SHORTCUTS_BAT = r"""@echo off
REM Adds StudioCast to the Start menu and the desktop.
set "TARGET=%~dp0StudioCast.exe"
if not exist "%TARGET%" set "TARGET=%~dp0StudioCast.bat"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "$s=New-Object -ComObject WScript.Shell;" ^
 "foreach($p in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'))){" ^
 " $l=$s.CreateShortcut((Join-Path $p 'StudioCast.lnk'));" ^
 " $l.TargetPath='%TARGET%'; $l.WorkingDirectory='%~dp0'; $l.IconLocation='%~dp0app\studiocast.ico'; $l.Save() }"
echo StudioCast shortcuts created on the desktop and in the Start menu.
pause
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-ai", action="store_true", help="leave out speech recognition and background removal")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    a = ap.parse_args()

    out = Path(a.out) / "StudioCast-Windows-x64"
    if out.exists():
        shutil.rmtree(out)
    runtime, app = out / "runtime", out / "app"
    build_runtime(runtime)
    install_wheels(runtime / "Lib" / "site-packages", with_ai=not a.no_ai)

    shutil.copytree(ROOT / "studiocast", app / "studiocast",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "run.py", app / "run.py")
    for f in ("README.md", "LICENSE"):
        if (ROOT / f).exists():
            shutil.copy2(ROOT / f, app / f)
    has_exe = build_launcher(out, ROOT / "build" / "launcher")
    (out / "StudioCast.bat").write_text(BAT.replace("\n", "\r\n"))
    (out / "StudioCast (debug console).bat").write_text(DEBUG_BAT.replace("\n", "\r\n"))
    (out / "Create shortcuts.bat").write_text(SHORTCUTS_BAT.replace("\n", "\r\n"))
    (out / "README.txt").write_text(README.replace("\n", "\r\n"))
    log(f"folder ready: {out}  ({_size(out) // 2**20} MB){'' if has_exe else '  [no .exe launcher]'}")

    if not a.no_zip:
        zpath = out.with_suffix(".zip")
        zpath.unlink(missing_ok=True)
        log("zipping…")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f in sorted(out.rglob("*")):
                if f.is_file():
                    z.write(f, Path(out.name) / f.relative_to(out))
        log(f"zip ready: {zpath}  ({zpath.stat().st_size // 2**20} MB)")


if __name__ == "__main__":
    main()
