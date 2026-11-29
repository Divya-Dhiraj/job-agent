"""Small operating-system helpers so Job Agent runs the same on macOS, Windows and Linux.

- open_path / open_url: show a file, folder or link with the system's default app
- keep_awake: don't let the computer sleep while a long job runs (macOS caffeinate, Windows SetThreadExecutionState)
- restart: the dashboard asks to be restarted (switching profile, code update). `jobagent ui` runs the server under a
  tiny supervisor that starts it again when it exits with RESTART_CODE — on every OS, with or without launchd.
"""
from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")
RESTART_CODE = 75            # "please start me again" (the supervisor in `jobagent ui` restarts the server)


def open_path(target: str | os.PathLike) -> None:
    """A file or folder in Finder / Explorer / the default app."""
    t = str(target)
    try:
        if IS_MAC:
            subprocess.run(["open", t], check=False)
        elif IS_WIN:
            os.startfile(t)  # type: ignore[attr-defined]  # noqa: S606
        else:
            subprocess.run(["xdg-open", t], check=False)
    except Exception:
        pass


def open_url(url: str) -> None:
    try:
        if IS_MAC:
            subprocess.run(["open", url], check=False)
        else:
            webbrowser.open(url)
    except Exception:
        pass


def keep_awake(seconds: int | None = None, pid: int | None = None) -> None:
    """Keep the computer awake: for `seconds`, or while process `pid` runs (best effort, never fails)."""
    try:
        if IS_MAC:
            args = ["/usr/bin/caffeinate", "-i"] + (["-u", "-d", "-t", str(seconds)] if seconds else []) + (["-w", str(pid)] if pid else [])
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif IS_WIN:            # this process keeps the system awake until it ends
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
            ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if seconds else 0))
    except Exception:
        pass


def supervised() -> bool:
    return os.environ.get("JOBAGENT_SUPERVISED") == "1" or os.environ.get("XPC_SERVICE_NAME") == "com.jobagent.ui"


def restart() -> bool:
    """Exit so the supervisor (or launchd) starts the dashboard again. False when nobody would restart it."""
    if os.environ.get("JOBAGENT_SUPERVISED") == "1":
        os._exit(RESTART_CODE)
    if os.environ.get("XPC_SERVICE_NAME") == "com.jobagent.ui":
        os._exit(0)                 # launchd KeepAlive
    return False


def pid_alive(pid: int) -> bool:
    """Is this process running? (os.kill(pid, 0) would END it on Windows.)"""
    if IS_WIN:
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # type: ignore[attr-defined]  # QUERY_LIMITED
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))  # type: ignore[attr-defined]
            ctypes.windll.kernel32.CloseHandle(h)  # type: ignore[attr-defined]
            return code.value == 259                                          # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, PermissionError, ValueError, OSError):
        return False


def detached() -> dict:
    """Popen options for a background process that outlives the dashboard."""
    if IS_WIN:
        return {"creationflags": 0x00000200 | 0x08000000}   # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    return {"start_new_session": True}


def venv_bin(name: str) -> Path:
    """A console script of this install (jobagent, …) — bin/ on macOS/Linux, Scripts\\*.exe on Windows."""
    here = Path(sys.executable).parent
    for cand in (here / name, here / f"{name}.exe", here / f"{name}.cmd"):
        if cand.exists():
            return cand
    return here / (f"{name}.exe" if IS_WIN else name)


def home_desktop() -> Path:
    """The user's Desktop (OneDrive keeps it elsewhere on many Windows PCs)."""
    if IS_WIN:
        for env in ("OneDrive", "USERPROFILE"):
            base = os.environ.get(env)
            if base and (Path(base) / "Desktop").is_dir():
                return Path(base) / "Desktop"
    return Path.home() / "Desktop"
