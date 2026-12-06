"""Static check of a Windows bundle: every DLL imported by any .exe/.dll/.pyd must be found
in the bundle (next to the importer, in runtime/, runtime/Library/bin, or a package's .libs dir)
or be a standard Windows system DLL. Needs mingw-w64 objdump. Usage: check_dlls.py <bundle dir>"""
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

SYSTEM = {d.lower() for d in """kernel32.dll user32.dll gdi32.dll advapi32.dll shell32.dll ole32.dll oleaut32.dll
comdlg32.dll comctl32.dll ws2_32.dll winmm.dll version.dll shlwapi.dll imm32.dll dwmapi.dll uxtheme.dll
setupapi.dll crypt32.dll bcrypt.dll ncrypt.dll secur32.dll iphlpapi.dll mpr.dll netapi32.dll userenv.dll
wtsapi32.dll dxgi.dll d3d11.dll d3d12.dll d3d9.dll dwrite.dll d2d1.dll dcomp.dll opengl32.dll glu32.dll
mf.dll mfplat.dll mfreadwrite.dll mfuuid.dll evr.dll strmiids.dll wmcodecdspuuid.dll propsys.dll mfplay.dll
avrt.dll ksuser.dll dbghelp.dll psapi.dll rpcrt4.dll ntdll.dll msvcrt.dll normaliz.dll wldap32.dll
winhttp.dll wininet.dll hid.dll cfgmgr32.dll powrprof.dll shcore.dll authz.dll dnsapi.dll winspool.drv
msimg32.dll usp10.dll dinput8.dll xinput1_4.dll mfcore.dll d3dcompiler_47.dll dxva2.dll msacm32.dll
cabinet.dll wintrust.dll crypt32.dll api-ms-win-core-synch-l1-2-0.dll comsupp.dll netutils.dll
oleacc.dll pdh.dll wevtapi.dll esent.dll sspicli.dll ntdsapi.dll credui.dll tdh.dll dhcpcsvc.dll
winusb.dll bluetoothapis.dll mswsock.dll wsock32.dll odbc32.dll mmdevapi.dll audioses.dll
windowscodecs.dll webservices.dll dsound.dll gdiplus.dll d3d10.dll d3d10_1.dll dxcore.dll
directml.dll ext-ms-win-gdi-desktop-l1-1-0.dll umpdc.dll bcryptprimitives.dll combase.dll imagehlp.dll
mscms.dll msi.dll uiautomationcore.dll icuuc.dll icu.dll avicap32.dll""".split()}


def imports(f: Path) -> list[str]:
    out = subprocess.run(["x86_64-w64-mingw32-objdump", "-p", str(f)], capture_output=True, text=True).stdout
    return re.findall(r"DLL Name: (\S+)", out)


def main(root: Path) -> int:
    files = [p for p in root.rglob("*") if p.suffix.lower() in (".exe", ".dll", ".pyd") and p.is_file()]
    have = defaultdict(list)
    for p in files:
        have[p.name.lower()].append(p)
    rt = root / "runtime"
    global_dirs = {rt, rt / "Library" / "bin", rt / "DLLs"}
    missing = defaultdict(list)
    for f in files:
        if "imageio_ffmpeg" in f.parts:  # standalone ffmpeg.exe, statically linked
            continue
        for dll in imports(f):
            d = dll.lower()
            if d in SYSTEM or d.startswith(("api-ms-win-", "ext-ms-")):
                continue
            found = have.get(d, [])
            ok = any(p.parent == f.parent or p.parent in global_dirs or p.parent.name.endswith(".libs")
                     or "site-packages" in p.parts for p in found)
            if not ok:
                missing[d].append(str(f.relative_to(root)))
    for d, users in sorted(missing.items()):
        print(f"MISSING {d}  <- {users[:3]}{' …' if len(users) > 3 else ''}")
    print(f"checked {len(files)} binaries, {len(missing)} unresolved DLL names")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
