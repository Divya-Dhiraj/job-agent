"""👥 Profiles: one Job Agent for several people, each kept fully apart.

A profile has its own database (jobs, applications, answers), answer bank, documents and photo, CVs and letters,
personal config (details, search roles, rules, Resume Matcher masters), personal Keychain items (Gmail, Telegram,
job-site password) — and its OWN Resume Matcher: a second container from the same image (own data volume, own
ports, own export folder on the Desktop), so the two people's CVs never mix, not even in Resume Matcher's dashboard.
The Resume Matcher fork's files and the first instance are not touched.

Switching (dashboard 👥 or `jobagent profile use <id>`) writes `active:` to config/profiles.yaml and restarts the
dashboard (launchd starts it again within seconds) — a CV being made finishes first. Scheduled runs and Gmail
checks go through every ready profile (`jobagent run --all-profiles`).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from . import config

RM_MAIN = "resume-matcher"
DEV_CMD = ('set -e\ncd /app/backend\npython -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload &\n'
           'cd /app/frontend\nexec npm run dev -- --hostname 0.0.0.0 --port 3000\n')


def _save(reg: dict) -> None:
    config.PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
    head = ("# 👥 Job Agent profiles — one per person. `active` is the one the dashboard and extension work for.\n"
            "# root: the profile's folders (data/, profile/, output/, config/). \".\" = the original folders.\n")
    tmp = config.PROFILES_PATH.with_suffix(".tmp")
    tmp.write_text(head + yaml.safe_dump(reg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(config.PROFILES_PATH)


def registry() -> dict:
    return config.profiles()


def ensure_registry(first_name: str) -> dict:
    """The first time: the person already using Job Agent becomes a named profile at the original folders."""
    if config.PROFILES_PATH.exists():
        return registry()
    pid = config.slug(first_name.split()[0]) if first_name else "default"
    reg = {"active": pid, "profiles": {pid: {"name": first_name, "root": "."}}}
    _save(reg)
    return reg


def root_of(pid: str) -> Path:
    p = registry()["profiles"][pid]
    return (config.ROOT / (p.get("root") or ".")).resolve()


def _personal_config(pid: str, name: str) -> Path:
    r = root_of(pid)
    return (config.SHARED_CONFIG_DIR if r == config.ROOT.resolve() else r / "config") / f"{name}.yaml"


def _read(path: Path) -> dict:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}


def status(pid: str) -> dict[str, Any]:
    """What's set up for this person (the dashboard shows it; scheduled runs only run ready profiles)."""
    r = root_of(pid)
    rm = _read(_personal_config(pid, "resume_matcher"))
    prof = _read(_personal_config(pid, "profile"))
    masters = {k: v for k, v in (rm.get("masters") or {}).items() if (v or {}).get("resume_id")}
    out = {"details": bool(prof.get("first_name") and prof.get("last_name")),
           "answer_bank": (r / "profile" / "answer_bank.yaml").exists(),
           "masters": sorted(masters), "rm_url": rm.get("dashboard_url"), "rm_api": rm.get("base_url"),
           "exports_dir": rm.get("exports_dir"), "rm_container": rm.get("container")}
    out["ready"] = out["details"] and out["answer_bank"] and bool(masters)
    missing = [w for w, ok in (("your details", out["details"]), ("answer bank", out["answer_bank"]),
                               ("master CVs", bool(masters))) if not ok]
    out["missing"] = missing
    return out


def listing() -> list[dict]:
    reg = registry()
    return [{"id": pid, "name": p.get("name") or ("" if pid == "default" else pid), "active": pid == reg["active"], "current": pid == config.PROFILE_ID,
             **status(pid)} for pid, p in reg["profiles"].items()]


# ---------------------------------------------------------------- a new person
def _free_port(start: int, taken: set[int]) -> int:
    import socket
    port = start
    while True:
        if port not in taken:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    return port
        port += 1


def _used_ports() -> set[int]:
    used = {3000, 8000, 8765, 8799, 11435}
    for pid in registry()["profiles"]:
        rm = _read(_personal_config(pid, "resume_matcher"))
        for k in ("base_url", "dashboard_url"):
            try:
                used.add(int(str(rm.get(k, "")).rsplit(":", 1)[1].split("/")[0]))
            except (IndexError, ValueError):
                pass
    return used


def create(name: str, pid: str | None = None, start_rm: bool = True) -> dict:
    """A new, empty profile: folders, personal config templates, its own Resume Matcher + Desktop export folder.
    Details, answer bank and master CVs are added later (the dashboard shows what's missing)."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the person's name.")
    me = registry() if config.PROFILES_PATH.exists() else ensure_registry(_current_name())
    pid = config.slug(pid or name.split()[0])
    if pid in me["profiles"]:
        raise ValueError(f"There's already a profile '{pid}'.")
    root = config.ROOT / "profiles" / pid
    for d in ("config", "profile/documents", "data/uploads", "output/applications"):
        (root / d).mkdir(parents=True, exist_ok=True)
    first, _, last = name.partition(" ")
    shared_profile = _read(config.SHARED_CONFIG_DIR / "profile.yaml")
    _write_yaml(root / "config" / "profile.yaml",
                "# Personal facts used in forms (no secrets) — fill in when you have them.\n",
                {"first_name": first, "last_name": last, "location_city": "", "country": shared_profile.get("country", "Germany")})
    used = _used_ports()
    api_port = _free_port(8001, used)
    ui_port = _free_port(3001, used | {api_port})
    from .osutil import home_desktop
    exports = home_desktop() / f"Resume Matcher - {name}"
    shared_rm = _read(config.SHARED_CONFIG_DIR / "resume_matcher.yaml")
    _write_yaml(root / "config" / "resume_matcher.yaml",
                f"# {name}'s own Resume Matcher (container resume-matcher-{pid}). Add the master CVs under masters:\n"
                "# when they're uploaded there, e.g.  analyst: {resume_id: <id>, label: Master CV for Analyst Roles}\n",
                {"base_url": f"http://localhost:{api_port}", "dashboard_url": f"http://localhost:{ui_port}",
                 "exports_dir": str(exports).replace(str(Path.home()), "~"), "container": f"resume-matcher-{pid}",
                 "timeout_s": shared_rm.get("timeout_s", 600), "tailor_prompt": shared_rm.get("tailor_prompt", "full"),
                 "tailor_extrapolation": shared_rm.get("tailor_extrapolation", "aggressive"),
                 "masters": {}, "default_master": shared_rm.get("default_master", "analyst")})
    # search roles + rules start as a copy (job areas, caps, schedule); edit them for this person in Settings
    for nm in ("search_terms", "rules"):
        src = config.SHARED_CONFIG_DIR / f"{nm}.yaml"
        data = _read(src)
        if nm == "rules":
            data["blacklist"] = []
        _write_yaml(root / "config" / f"{nm}.yaml", f"# {name}'s {nm.replace('_', ' ')} (started as a copy — adjust them)\n", data)
    exports.mkdir(parents=True, exist_ok=True)
    me["profiles"][pid] = {"name": name, "root": f"profiles/{pid}"}
    _save(me)
    out = {"id": pid, "name": name, "root": str(root), "exports_dir": str(exports),
           "rm_dashboard": f"http://localhost:{ui_port}", "rm_api": f"http://localhost:{api_port}"}
    if start_rm:
        out["rm"] = start_resume_matcher(pid)
    return out


def _current_name() -> str:
    p = _read(config.SHARED_CONFIG_DIR / "profile.yaml")
    return f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()


def _write_yaml(path: Path, head: str, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


# ---------------------------------------------------------------- the person's own Resume Matcher
def compose_file(pid: str) -> Path:
    return root_of(pid) / "resume-matcher.compose.yml"


def _main_env() -> dict[str, str]:
    """The first instance's AI settings (same image, same bridge) — nothing personal."""
    keep = ("LOG_LEVEL", "LOG_LLM", "LLM_PROVIDER", "LLM_MODEL", "LLM_API_BASE", "RELOAD", "NODE_ENV", "NEXT_TELEMETRY_DISABLED")
    try:
        env = json.loads(subprocess.run(["docker", "inspect", RM_MAIN, "--format", "{{json .Config.Env}}"],
                                        capture_output=True, text=True, timeout=20).stdout or "[]")
    except Exception:
        env = []
    out = {k: v for k, _, v in (e.partition("=") for e in env) if k in keep}
    return {"RELOAD": "true", "NODE_ENV": "development", "NEXT_TELEMETRY_DISABLED": "1", **out,
            "FRONTEND_BASE_URL": "http://localhost:3000"}


def write_compose(pid: str) -> Path:
    from .rm_setup import repo_path
    RM_REPO = repo_path()
    if not RM_REPO:
        raise RuntimeError("Resume Matcher isn't installed yet — run: uv run jobagent rm install")
    rm = _read(_personal_config(pid, "resume_matcher"))
    api_port = int(rm["base_url"].rsplit(":", 1)[1])
    ui_port = int(rm["dashboard_url"].rsplit(":", 1)[1])
    exports = os.path.expanduser(rm["exports_dir"])
    doc = {"name": f"resume-matcher-{pid}",
           "services": {"resume-matcher": {
               "image": "resume-matcher-local:latest", "container_name": rm.get("container") or f"resume-matcher-{pid}",
               "command": ["/bin/sh", "-c", DEV_CMD],
               "ports": [f"{ui_port}:3000", f"{api_port}:8000"],
               "volumes": [f"{RM_REPO}/apps/backend/app:/app/backend/app", f"{RM_REPO}/apps/frontend:/app/frontend",
                           "/app/frontend/node_modules", "/app/frontend/.next", "data:/app/backend/data", f"{exports}:/app/exports"],
               "environment": _main_env(), "restart": "unless-stopped"}},
           "volumes": {"data": {}}}
    p = compose_file(pid)
    p.write_text(f"# {pid}'s own Resume Matcher — made by Job Agent (jobagent profile). Same image as the main one;\n"
                 "# own data volume, ports and export folder. Start: docker compose -f <this file> up -d\n"
                 + yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return p


def start_resume_matcher(pid: str, wait_s: int = 240) -> dict:
    rm = _read(_personal_config(pid, "resume_matcher"))
    if not rm.get("container"):
        return {"ok": True, "message": "uses the main Resume Matcher"}
    p = write_compose(pid)
    r = subprocess.run(["docker", "compose", "-f", str(p), "up", "-d"], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        return {"ok": False, "message": (r.stderr or r.stdout)[-400:]}
    _copy_rm_settings(rm["container"])
    import httpx
    t0 = time.time()
    while time.time() - t0 < wait_s:
        try:
            if httpx.get(f"{rm['base_url']}/api/v1/health", timeout=3).status_code == 200:
                return {"ok": True, "message": f"running — dashboard {rm['dashboard_url']}"}
        except Exception:
            pass
        time.sleep(3)
    return {"ok": False, "message": "started, but not answering yet — give it a minute"}


def _copy_rm_settings(container: str) -> None:
    """Same AI + layout settings as the main Resume Matcher (no resumes, no personal data) — only the first time."""
    has = subprocess.run(["docker", "exec", container, "test", "-f", "/app/backend/data/config.json"], capture_output=True)
    if has.returncode == 0:
        return
    cfg = subprocess.run(["docker", "exec", RM_MAIN, "cat", "/app/backend/data/config.json"], capture_output=True, timeout=20)
    if cfg.returncode != 0 or not cfg.stdout:
        return
    tmp = config.SHARED_DATA_DIR / f".rm-config-{container}.json"
    tmp.write_bytes(cfg.stdout)
    try:
        subprocess.run(["docker", "cp", str(tmp), f"{container}:/app/backend/data/config.json"], capture_output=True, timeout=20)
    finally:
        tmp.unlink(missing_ok=True)


def ensure_resume_matchers() -> None:
    """At login / dashboard start: every profile's own Resume Matcher is running (docker restarts them anyway)."""
    for pid in registry()["profiles"]:
        rm = _read(_personal_config(pid, "resume_matcher"))
        if rm.get("container"):
            subprocess.run(["docker", "start", rm["container"]], capture_output=True, timeout=60)


# ---------------------------------------------------------------- switching
def use(pid: str, restart: bool = True) -> dict:
    reg = registry()
    if pid not in reg["profiles"]:
        raise ValueError(f"No profile '{pid}'.")
    reg["active"] = pid
    _save(reg)
    name = reg["profiles"][pid].get("name") or pid
    if not restart:
        return {"message": f"👥 {name} is the active profile now."}
    from . import osutil
    if osutil.supervised():
        def bye():
            from . import busy
            time.sleep(1.0)                          # the answer reaches the browser first
            waited = 0
            while busy.active() and waited < 45 * 60:   # a CV being made finishes first
                time.sleep(5); waited += 5
            osutil.restart()                         # the dashboard starts again, for the new profile
        threading.Thread(target=bye, daemon=True).start()
        try:
            from . import services
            if services.installed("bot"):
                services.restart("bot")
        except Exception:
            pass
        return {"message": f"👥 Switching to {name}… the page reloads in a few seconds.", "restarting": True}
    return {"message": f"👥 {name} is active — restart Job Agent to finish switching.", "restarting": False}

