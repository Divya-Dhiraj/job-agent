"""Background services — the same seven jobs on every OS:

  ui            the dashboard (http://127.0.0.1:8765) — starts at login, stays up
  bot           the Telegram bot (only when Telegram is set up)
  resumematcher keeps Docker + Resume Matcher (every profile's) running — at login and every 15 min
  run           job search at 07:00 and 13:00
  gmail         replies + follow-ups every 3 hours
  weekly        weekly report, Sunday 18:00
  backup        database backup, 06:50

macOS: launchd agents (launchd.py). Windows: the dashboard (and bot) start from your Startup folder (no admin rights
needed); the timed jobs are Task Scheduler tasks in the "JobAgent" folder. Each runs a small hidden .vbs → .cmd wrapper
in data/windows/ (logs in data/logs/). Linux: printed instructions (systemd/cron).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import config, osutil, secrets

NAMES = ("ui", "bot", "resumematcher", "run", "gmail", "weekly", "backup")
ARGS = {"ui": ["ui", "--no-open"], "bot": ["bot"], "resumematcher": ["rm", "ensure"],
        "run": ["run", "--trigger", "schedule", "--wait"], "gmail": ["gmail", "poll"], "weekly": ["weekly"], "backup": ["backup"]}
WIN_AT_LOGIN = ("ui", "bot", "resumematcher")   # Startup folder: an "at log on" task would need admin rights
WIN_TRIGGERS = {   # name → list of (task suffix, schtasks schedule args)
    "ui": [],
    "bot": [],
    "resumematcher": [("", ["/SC", "MINUTE", "/MO", "15"])],
    "run": [(" 07", ["/SC", "DAILY", "/ST", "07:00"]), (" 13", ["/SC", "DAILY", "/ST", "13:00"])],
    "gmail": [("", ["/SC", "HOURLY", "/MO", "3"])],
    "weekly": [("", ["/SC", "WEEKLY", "/D", "SUN", "/ST", "18:00"])],
    "backup": [("", ["/SC", "DAILY", "/ST", "06:50"])],
}
WIN_DIR = config.SHARED_DATA_DIR / "windows"
LOG_DIR = config.SHARED_DATA_DIR / "logs"


def wanted() -> list[str]:
    """The bot only when Telegram is paired."""
    return [n for n in NAMES if n != "bot" or secrets.get("telegram_bot_token")]


# ---------------------------------------------------------------- Windows: Task Scheduler
def _task(name: str, suffix: str = "") -> str:
    return f"JobAgent\\{name}{suffix}"


def _win_wrappers(name: str) -> Path:
    WIN_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    exe = osutil.venv_bin("jobagent")
    cmd = WIN_DIR / f"{name}.cmd"
    scheduled = "set JOBAGENT_SCHEDULED=1\r\n" if name not in ("ui", "bot") else ""   # runs once per profile
    log = LOG_DIR / f"jobagent.{name}.log"
    cmd.write_text("@echo off\r\n"
                   f'cd /d "{config.ROOT}"\r\n'
                   "set PYTHONUNBUFFERED=1\r\nset PYTHONIOENCODING=utf-8\r\n"
                   f"{scheduled}"
                   f'"{exe}" {" ".join(ARGS[name])} >> "{log}" 2>&1\r\n', encoding="utf-8")
    vbs = WIN_DIR / f"{name}.vbs"          # runs the .cmd without a console window popping up
    vbs.write_text(f'CreateObject("WScript.Shell").Run """{cmd}""", 0, False\r\n', encoding="utf-8")
    return vbs


def _startup_dir() -> Path:
    import os
    return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _startup_file(name: str) -> Path:
    return _startup_dir() / f"JobAgent {name}.vbs"


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def _win_install(names: list[str]) -> list[str]:
    lines = []
    for n in names:
        vbs = _win_wrappers(n)
        if n in WIN_AT_LOGIN:
            try:
                _startup_dir().mkdir(parents=True, exist_ok=True)
                _startup_file(n).write_text(vbs.read_text(encoding="utf-8"), encoding="utf-8")
                lines.append(f"✓ {n} (starts when you log in)")
            except OSError as exc:
                lines.append(f"✗ {n} {exc}")
        for suffix, sched in WIN_TRIGGERS[n]:
            r = _schtasks("/Create", "/F", "/TN", _task(n, suffix), "/TR", f'wscript.exe "{vbs}"', *sched)
            lines.append(f"{'✓' if r.returncode == 0 else '✗'} {n}{suffix} {(r.stderr or '').strip()[:160]}")
    for n in ("resumematcher", "ui"):                 # start them now too, not only at the next log-in
        if n in names:
            subprocess.Popen(["wscript.exe", str(WIN_DIR / f"{n}.vbs")], **osutil.detached())
    return lines


def _win_uninstall() -> list[str]:
    out = []
    for n in WIN_AT_LOGIN:
        f = _startup_file(n)
        if f.exists():
            f.unlink()
            out.append(f"removed {n} from Startup")
    for n in NAMES:
        for suffix, _ in WIN_TRIGGERS[n]:
            _schtasks("/End", "/TN", _task(n, suffix))
            r = _schtasks("/Delete", "/F", "/TN", _task(n, suffix))
            if r.returncode == 0:
                out.append(f"removed {n}{suffix}")
    return out or ["nothing was installed"]


# ---------------------------------------------------------------- one interface
def install(only: list[str] | None = None) -> str:
    names = [n for n in wanted() if not only or n in only]
    if osutil.IS_MAC:
        from . import launchd
        return launchd.install([f"com.jobagent.{n}" for n in names] if only else None)
    if osutil.IS_WIN:
        lines = _win_install(names)
        if not only:
            lines += ["", "Tip: Settings → System → Power: keep the PC from sleeping at 07:00 / 13:00 (or the search runs later)."]
        return "\n".join(lines)
    return ("Automatic start isn't set up on Linux yet. Add these to your login items / cron:\n" +
            "\n".join(f"  {osutil.venv_bin('jobagent')} {' '.join(ARGS[n])}" for n in names))


def uninstall() -> str:
    if osutil.IS_MAC:
        from . import launchd
        return launchd.uninstall()
    if osutil.IS_WIN:
        return "\n".join(_win_uninstall())
    return "Nothing to remove on Linux."


def installed(name: str) -> bool:
    if osutil.IS_MAC:
        return (Path.home() / "Library" / "LaunchAgents" / f"com.jobagent.{name}.plist").exists()
    if osutil.IS_WIN:
        if name in WIN_AT_LOGIN and _startup_file(name).exists():
            return True
        return bool(WIN_TRIGGERS[name]) and _schtasks("/Query", "/TN", _task(name, WIN_TRIGGERS[name][0][0])).returncode == 0
    return False


def pid(name: str) -> int | None:
    """>0 running (pid), -1 installed but not running, None not managed by the OS."""
    if osutil.IS_MAC:
        r = subprocess.run(["launchctl", "list", f"com.jobagent.{name}"], capture_output=True, text=True)
        if r.returncode != 0:
            return None
        for line in r.stdout.splitlines():
            if '"PID"' in line:
                return int(line.split("=")[1].strip(" ;"))
        return -1
    if osutil.IS_WIN and installed(name):
        if name in WIN_AT_LOGIN:                     # started from Startup: no task to ask
            return -1
        r = _schtasks("/Query", "/TN", _task(name), "/FO", "LIST", "/V")
        return 1 if "Running" in (r.stdout or "") else -1
    return None


def start(name: str) -> None:
    if osutil.IS_MAC:
        import os
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/com.jobagent.{name}"], capture_output=True)
    elif osutil.IS_WIN:
        if name in WIN_AT_LOGIN:
            subprocess.Popen(["wscript.exe", str(WIN_DIR / f"{name}.vbs")], **osutil.detached())
        else:
            _schtasks("/Run", "/TN", _task(name, WIN_TRIGGERS[name][0][0]))


def restart(name: str) -> None:
    if osutil.IS_MAC:
        import os
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.jobagent.{name}"], capture_output=True, timeout=15)
    elif osutil.IS_WIN:
        if name in WIN_AT_LOGIN:
            start(name)              # the bot / dashboard: a second start finds the first running and steps aside
        else:
            _schtasks("/End", "/TN", _task(name))
            _schtasks("/Run", "/TN", _task(name))


def stop(name: str) -> None:
    if osutil.IS_MAC:
        import os
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/com.jobagent.{name}"], capture_output=True)
    elif osutil.IS_WIN:
        _schtasks("/End", "/TN", _task(name))
