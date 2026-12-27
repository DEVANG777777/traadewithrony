"""TradeWithRony Desktop App Launcher (dedicated port 8001, zero console window).

Behavior:
- Reuses running TradeWithRony background server on 127.0.0.1:8001 if healthy.
- Otherwise starts FastAPI/Uvicorn silently in the background (survives window close so Paper Trading Auto-Bot keeps running).
- Opens a sleek standalone Desktop App window (Chrome/Edge --app mode with isolated profile).
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
PID_FILE = DATA_DIR / "desktop_server.pid"
SERVER_LOG = LOGS_DIR / "desktop_server.log"
PROFILE_DIR = DATA_DIR / "app_window_profile"

APP_HOST = "127.0.0.1"
APP_PORT = 8001
APP_URL = f"http://{APP_HOST}:{APP_PORT}/?terminal=1"
CHECK_URL = f"http://{APP_HOST}:{APP_PORT}/api/paper/state"

BROWSER_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


def _msgbox(title: str, text: str, flags: int = 0x40) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:
        pass


def _auth_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    env_path = BASE_DIR / ".env"
    user = pwd = ""
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if line.startswith("APP_AUTH_USER="):
                user = line.split("=", 1)[1].strip().strip('"').strip("'")
            elif line.startswith("APP_AUTH_PASS="):
                pwd = line.split("=", 1)[1].strip().strip('"').strip("'")
    if user and pwd:
        tok = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {tok}"
    return headers


def _is_our_server_running(timeout: float = 1.5) -> bool:
    try:
        req = urllib.request.Request(CHECK_URL, headers=_auth_headers())
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok") and data.get("zero_broker_orders"))
    except Exception:
        return False


def _is_port_busy_other() -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((APP_HOST, APP_PORT)) == 0


def _start_backend_server() -> tuple[bool, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    python_exe = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    if not python_exe.exists():
        python_exe = Path(sys.executable)

    if _is_port_busy_other() and not _is_our_server_running():
        return (
            False,
            f"Port {APP_PORT} પર બીજી કોઈ app પહેલેથી ચાલુ છે. કૃપા કરીને તેને બંધ કરીને ફરી પ્રયત્ન કરો.",
        )

    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )

    log_fh = open(SERVER_LOG, "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [
                str(python_exe),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                APP_HOST,
                "--port",
                str(APP_PORT),
            ],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            creationflags=creationflags,
            close_fds=False,
        )
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except Exception as exc:
        log_fh.close()
        return False, f"Server શરૂ ન થઈ શક્યું: {exc}"
    finally:
        # Child inherits handle; safe to close parent reference
        try:
            log_fh.close()
        except Exception:
            pass

    deadline = time.time() + 45.0
    while time.time() < deadline:
        if _is_our_server_running(timeout=1.5):
            return True, "OK"
        time.sleep(0.5)
    return False, f"Server શરૂ થવામાં વધારે સમય લાગ્યો. Log જુઓ: {SERVER_LOG}"


def _open_app_window(url: str) -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    browser = next((p for p in BROWSER_CANDIDATES if p.exists()), None)
    if browser is not None:
        args = [
            str(browser),
            f"--app={url}",
            f"--user-data-dir={PROFILE_DIR}",
            "--window-size=1440,900",
            "--start-maximized",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
        ]
        subprocess.Popen(args, cwd=str(BASE_DIR), close_fds=True)
        return
    import webbrowser
    webbrowser.open(url)


def main() -> int:
    server_only = "--server-only" in sys.argv
    if not _is_our_server_running():
        ok, err = _start_backend_server()
        if not ok:
            if not server_only:
                _msgbox("TradeWithRony Error", err, 0x10)
            return 1
    if not server_only:
        _open_app_window(APP_URL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
