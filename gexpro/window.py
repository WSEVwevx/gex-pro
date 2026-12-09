"""GEX PRO as a desktop app: one window, no console; the service stops when the window is closed, except near the
session (05:00 ET to 30 min after the close), when the 09:30 plan and the live stream need it.

    pythonw -m gexpro.window              (the shortcut: python tools/make_shortcut.py)

  1. If GEX PRO already answers on the port, just open another window onto it.
  2. If another program holds the port, say so in a message box and stop.
  3. Otherwise start the service hidden (`serve --auto --window`, the same as START.bat plus the idle stop), with its
     log in %LOCALAPPDATA%\\gexsys\\logs\\window.log, wait for it, and open the window.

The window is Microsoft Edge in app mode (its own profile, no tabs or address bar); without Edge, the default browser.
The page beats /api/heartbeat every 15 s; 3 minutes after the last window closes, and never while a refresh or a
rebuild is writing, and outside the session hold, the service stops (gexpro/server.py watch_idle). START.bat still works as before (no idle stop)."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HOST, PORT = "127.0.0.1", 8765
URL = f"http://{HOST}:{PORT}"
ROOT = Path(__file__).resolve().parents[1]
WAIT = 180.0                                  # the first start runs the catch-up before it answers (a git fetch)


def local_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"


def ours(url: str = URL, timeout: float = 2.0) -> bool:
    """True when GEX PRO answers at url (its /api/markets is a JSON list or object of markets)."""
    try:
        with urllib.request.urlopen(f"{url}/api/markets", timeout=timeout) as r:
            json.loads(r.read())
        return True
    except (OSError, ValueError):
        return False


def port_busy(host: str = HOST, port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


def service_env(base: dict | None = None) -> dict:
    env = dict(os.environ if base is None else base)
    env["GEX_OFF_HOSTS"] = "api.nasdaq.com,cboe.com"     # = START.bat: hosts this computer never asks (feeds/hostswitch.py)
    env["GEX_LSE"] = "1"                        # = START.bat: the LSE smile, this PC only
    env["GEX_TRADIER"] = "1"                    # = START.bat: the owner's Tradier chain, this PC only
    return env


def service_cmd(python: str = sys.executable) -> list[str]:
    py = Path(python)
    if py.name.lower() == "pythonw.exe" and (py.parent / "python.exe").exists():
        python = str(py.parent / "python.exe")  # the service runs hidden either way (CREATE_NO_WINDOW)
    return [python, "-m", "gexpro", "--log-level", "WARNING", "serve", "--auto", "--window"]


def start_service() -> subprocess.Popen:
    logs = local_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    out = open(logs / "window.log", "ab")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(service_cmd(), cwd=ROOT, env=service_env(), stdout=out, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=flags)


def edge() -> str | None:
    for p in (shutil.which("msedge"),
              *(Path(os.environ.get(v, "")) / "Microsoft/Edge/Application/msedge.exe"
                for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"))):
        if p and Path(p).is_file():
            return str(p)
    return None


def window_cmd(browser: str, url: str = URL) -> list[str]:
    return [browser, f"--app={url}", f"--user-data-dir={local_dir() / 'window'}", "--no-first-run"]


def open_window(url: str = URL) -> None:
    b = edge()
    if b:
        subprocess.Popen(window_cmd(b, url), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    else:
        webbrowser.open(url)


def message(text: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "GEX PRO", 0x30)
    except (ImportError, AttributeError, OSError):
        print(text, file=sys.stderr)


def wait_for(proc, timeout: float = WAIT, every: float = 0.5, check=None) -> bool:
    check = check or ours                    # looked up when called (a default would bind it once, at import)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        if proc.poll() is not None:
            return False
        time.sleep(every)
    return False


def main() -> int:
    if ours():
        open_window()
        return 0
    if port_busy():
        message(f"Another program is using port {PORT}, so GEX PRO cannot start.\n"
                "Close it (or a START.bat window that has stopped) and try again.")
        return 1
    proc = start_service()
    if not wait_for(proc):
        message("GEX PRO did not start. Its log: " + str(local_dir() / "logs" / "window.log"))
        return 1
    open_window()
    return 0


if __name__ == "__main__":
    sys.exit(main())
