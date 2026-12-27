"""Cleanly stop the TradeWithRony Desktop background server on port 8001."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PID_FILE = BASE_DIR / "data" / "desktop_server.pid"
APP_PORT = 8001


def _msgbox(title: str, text: str, flags: int = 0x40) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:
        pass


def _find_server_pids() -> list[int]:
    pids: set[int] = set()
    if PID_FILE.exists():
        try:
            pids.add(int(PID_FILE.read_text(encoding="utf-8").strip()))
        except Exception:
            pass
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort {APP_PORT} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess",
            ],
            text=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        for line in out.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.add(int(line))
    except Exception:
        pass

    verified: list[int] = []
    for pid in sorted(pids):
        try:
            cmd = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction SilentlyContinue).CommandLine",
                ],
                text=True,
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            ).strip()
            if "uvicorn" in cmd.lower() and "app.main:app" in cmd.lower() and str(APP_PORT) in cmd:
                verified.append(pid)
        except Exception:
            pass
    return verified


def main() -> int:
    silent = "--silent" in sys.argv
    pids = _find_server_pids()
    stopped = 0
    for pid in pids:
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            if res.returncode == 0:
                stopped += 1
        except Exception:
            pass
    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
    except Exception:
        pass

    if not silent:
        if stopped > 0:
            _msgbox(
                "TradeWithRony",
                "TradeWithRony background server અને Auto-Bot બંધ થઈ ગયા છે.",
                0x40,
            )
        else:
            _msgbox(
                "TradeWithRony",
                "હાલમાં TradeWithRony background server ચાલુ નથી.",
                0x40,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
