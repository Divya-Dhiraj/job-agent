"""Generate and (un)install the launchd agents (spec §12).

Plists are written to data/launchd/ (they contain this Mac's paths) and, on install, copied to ~/Library/LaunchAgents.
Windows uses Task Scheduler instead — see services.py, which is the entry point for both.
The pmset wake schedule needs sudo, so the user runs that one command themselves.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import config

AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
LOG_DIR = config.SHARED_DATA_DIR / "logs"
PMSET_HINT = "sudo pmset repeat wakeorpoweron MTWRFSU 06:55:00"


def _bin() -> str:
    from .osutil import venv_bin
    return str(venv_bin("jobagent"))


def _base(label: str, args: list[str], **extra) -> dict:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return {
        "Label": label, "ProgramArguments": args, "WorkingDirectory": str(config.ROOT),
        "StandardOutPath": str(LOG_DIR / f"{label}.log"), "StandardErrorPath": str(LOG_DIR / f"{label}.err.log"),
        "EnvironmentVariables": {"PATH": f"{Path(sys.executable).parent}:{Path.home()}/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                 "PYTHONUNBUFFERED": "1"},
        "ProcessType": "Background", **extra,
    }


def plists() -> dict[str, dict]:
    jb = _bin()
    caff = "/usr/bin/caffeinate"
    return {
        # the bot answers taps: normal priority (macOS throttles "Background" processes heavily)
        "com.jobagent.bot": {**_base("com.jobagent.bot", [jb, "bot"], RunAtLoad=True, KeepAlive=True, ThrottleInterval=30),
                             "ProcessType": "Standard"},
        # the app (http://127.0.0.1:8765) stays up so it can be opened from the phone via Tailscale
        "com.jobagent.ui": {**_base("com.jobagent.ui", [jb, "ui", "--no-open"], RunAtLoad=True, KeepAlive=True,
                                    ThrottleInterval=60), "ProcessType": "Standard"},
        "com.jobagent.resumematcher": _base("com.jobagent.resumematcher", [jb, "rm", "ensure"],
            RunAtLoad=True, StartInterval=900),
        "com.jobagent.run": _base("com.jobagent.run", [caff, "-i", jb, "run", "--trigger", "schedule", "--wait"],
            StartCalendarInterval=[{"Hour": 7, "Minute": 0}, {"Hour": 13, "Minute": 0}]),
        "com.jobagent.gmail": _base("com.jobagent.gmail", [jb, "gmail", "poll"], StartInterval=3 * 3600),
        "com.jobagent.weekly": _base("com.jobagent.weekly", [jb, "weekly"], StartCalendarInterval={"Weekday": 0, "Hour": 18, "Minute": 0}),
        "com.jobagent.backup": _base("com.jobagent.backup", [jb, "backup"], StartCalendarInterval={"Hour": 6, "Minute": 50}),
    }


def write() -> list[Path]:
    out_dir = config.SHARED_DATA_DIR / "launchd"
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for label, data in plists().items():
        p = out_dir / f"{label}.plist"
        with p.open("wb") as fh:
            plistlib.dump(data, fh)
        paths.append(p)
    return paths


def install(only: list[str] | None = None) -> str:
    uid = os.getuid()
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    lines = []
    for p in write():
        if only and p.stem not in only:
            continue
        dest = AGENTS_DIR / p.name
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(dest)], capture_output=True)
        shutil.copy(p, dest)
        r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(dest)], capture_output=True, text=True)
        lines.append(f"{'✓' if r.returncode == 0 else '✗'} {p.stem} {r.stderr.strip()}")
    if only:
        return "\n".join(lines)
    lines += ["", "Wake the Mac before the 07:00 run (needs your password, run it yourself):", f"  {PMSET_HINT}",
              "Also: System Settings → Battery/Energy → 'Prevent automatic sleeping when the display is off', keep on power."]
    return "\n".join(lines)


def uninstall() -> str:
    uid = os.getuid()
    lines = []
    for label in plists():
        dest = AGENTS_DIR / f"{label}.plist"
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(dest)], capture_output=True)
        if dest.exists():
            dest.unlink()
        lines.append(f"removed {label}")
    return "\n".join(lines)
