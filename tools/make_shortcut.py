"""Makes the GEX PRO desktop shortcut (Windows): the icon from the site's app icons, the target `pythonw -m gexpro.window`.

    python tools/make_shortcut.py            (writes %LOCALAPPDATA%\\gexsys\\gexpro.ico and Desktop\\GEX PRO.lnk)
    python tools/make_shortcut.py --ico-only

Nothing starts with Windows (the owner's choice); the shortcut only opens the app when clicked."""
from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PNGS = [ROOT / "dashboard/assets/app-192.png", ROOT / "dashboard/assets/app-512.png"]


def png_size(b: bytes) -> tuple[int, int]:
    if b[:8] != b"\x89PNG\r\n\x1a\n" or b[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    return struct.unpack(">II", b[16:24])


def ico(pngs: list[bytes]) -> bytes:
    """An ICO holding PNG images (Windows Vista and later read these); 256 px and up is written as 0."""
    head = struct.pack("<HHH", 0, 1, len(pngs))
    off, dirs = 6 + 16 * len(pngs), b""
    for b in pngs:
        w, h = png_size(b)
        dirs += struct.pack("<BBBBHHII", w if w < 256 else 0, h if h < 256 else 0, 0, 0, 1, 32, len(b), off)
        off += len(b)
    return head + dirs + b"".join(pngs)


def pythonw() -> str:
    p = Path(sys.executable)
    w = p.with_name("pythonw.exe")
    return str(w if w.exists() else p)


SHORTCUT_PS = ("$lnk=Join-Path ([Environment]::GetFolderPath('Desktop')) 'GEX PRO.lnk';"
               "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($lnk);"
               "$s.TargetPath=$env:GX_PY;$s.Arguments='-m gexpro.window';$s.WorkingDirectory=$env:GX_ROOT;"
               "$s.IconLocation=$env:GX_ICO;$s.Description='GEX PRO';$s.Save();$lnk")


def main() -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--ico-only", action="store_true")
    args = a.parse_args()
    out = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"
    out.mkdir(parents=True, exist_ok=True)
    icon = out / "gexpro.ico"
    icon.write_bytes(ico([p.read_bytes() for p in PNGS]))
    print("icon:", icon)
    if args.ico_only:
        return 0
    # Windows says where the Desktop is: OneDrive often moves it (C:\\Users\\<name>\\OneDrive\\Desktop), and
    # Path.home() / "Desktop" then does not exist (the first run on the owner's PC failed so, 2026-11-29)
    ps = SHORTCUT_PS
    env = dict(os.environ, GX_PY=pythonw(), GX_ROOT=str(ROOT), GX_ICO=str(icon))
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr.strip(), file=sys.stderr)
        return 1
    print("shortcut:", r.stdout.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
