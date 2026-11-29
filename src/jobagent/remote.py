"""Private remote access to the app through Tailscale (only your own devices).

`jobagent remote setup`:
  1. reads this Mac's Tailscale name and your Tailscale login,
  2. runs `tailscale serve --bg 8765` → https://<mac>.<tailnet>.ts.net proxies to 127.0.0.1:8765
     (the app keeps listening on localhost only; nothing is opened to the LAN or the internet),
  3. remembers the name + login in config/remote.yaml so the app accepts that host and that login only.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import yaml

from . import config

REMOTE_PATH = config.SHARED_CONFIG_DIR / "remote.yaml"
CLI_CANDIDATES = ["tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale",
                  r"C:\Program Files\Tailscale\tailscale.exe",
                  "/opt/homebrew/bin/tailscale"]


class RemoteError(RuntimeError):
    pass


def cli() -> str:
    for c in CLI_CANDIDATES:
        path = shutil.which(c) or (c if Path(c).exists() else None)
        if path:
            return path
    raise RemoteError("Tailscale isn't installed on this Mac yet (https://tailscale.com/download/mac).")


def status() -> dict:
    r = subprocess.run([cli(), "status", "--json"], capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RemoteError(f"Tailscale isn't running or you're not signed in: {r.stderr.strip()[:200]}")
    data = json.loads(r.stdout)
    if data.get("BackendState") != "Running":
        raise RemoteError(f"Tailscale is {data.get('BackendState')}: open the Tailscale app and sign in.")
    return data


def settings() -> dict:
    return yaml.safe_load(REMOTE_PATH.read_text()) if REMOTE_PATH.exists() else {}


def url() -> str | None:
    s = settings()
    return f"https://{s['host']}" if s.get("enabled") and s.get("host") else None


def _serve(cmd: list[str], wait_s: int = 45) -> tuple[int, str]:
    """Run `tailscale serve`. If Serve/HTTPS isn't enabled on the tailnet yet, the CLI prints an approval link
    and waits; we return that link as an error instead of hanging."""
    import re
    import time
    import threading
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: list[str] = []
    threading.Thread(target=lambda: lines.extend(iter(proc.stdout.readline, "")), daemon=True).start()
    deadline = time.time() + wait_s
    while time.time() < deadline:
        out = "".join(lines)
        if (link := re.search(r"https://login\.tailscale\.com/f/\S+", out)):
            proc.kill()
            raise RemoteError(f"Tailscale needs your OK first: open {link.group(0)} , sign in and click Enable, "
                              "then run setup again.")
        if proc.poll() is not None:
            time.sleep(0.2)
            return proc.returncode, "".join(lines)
        time.sleep(0.3)
    proc.kill()
    raise RemoteError(f"`tailscale serve` didn't finish: {''.join(lines).strip()[:300]}")


def setup(port: int = 8765) -> dict:
    st = status()
    me = st.get("Self") or {}
    host = (me.get("DNSName") or "").rstrip(".")
    if not host:
        raise RemoteError("Couldn't read this Mac's Tailscale name — enable MagicDNS in the Tailscale admin console.")
    users = st.get("User") or {}
    login = (users.get(str(me.get("UserID"))) or {}).get("LoginName")
    code, out = _serve([cli(), "serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"])
    if code != 0:
        raise RemoteError(f"`tailscale serve` failed: {out.strip()[:300]} — "
                          "you may need to enable HTTPS certificates in the Tailscale admin console (DNS → HTTPS).")
    data = {"enabled": True, "host": host, "login": login, "port": port}
    REMOTE_PATH.write_text("# Private remote access via Tailscale Serve (written by `jobagent remote setup`)\n"
                           + yaml.safe_dump(data, sort_keys=False))
    return data


def disable() -> None:
    try:
        subprocess.run([cli(), "serve", "--https=443", "off"], capture_output=True, timeout=30)
    except RemoteError:
        pass
    s = settings()
    s["enabled"] = False
    REMOTE_PATH.write_text(yaml.safe_dump(s, sort_keys=False))
