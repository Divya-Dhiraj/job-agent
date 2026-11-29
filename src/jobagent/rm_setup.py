"""Resume Matcher on this computer: install it, keep it running, pick the master CVs — macOS, Windows and Linux.

Resume Matcher (a fork with Desktop export, cover letters and the Claude/Gemini bridge) runs in Docker. Job Agent
only talks to its API. The machine-level settings (where the clone lives) are in config/machine.yaml (not in git).
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import yaml

from . import config, osutil

FORK_URL = os.environ.get("JOBAGENT_RM_REPO_URL", "https://github.com/Divya-Dhiraj/Resume-Matcher.git")
MACHINE = config.SHARED_CONFIG_DIR / "machine.yaml"
MAIN = "resume-matcher"
BRIDGE_PORT = 11435


def machine() -> dict:
    try:
        return yaml.safe_load(MACHINE.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}


def save_machine(**kv) -> None:
    data = {**machine(), **kv}
    MACHINE.write_text("# This computer's own settings (not in git)\n" + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def repo_path() -> Path | None:
    m = machine().get("resume_matcher_repo")
    cands = ([Path(os.path.expanduser(m))] if m else []) + [config.ROOT.parent / "Resume-Matcher",
                                                            Path.home() / "Projects" / "Resume-Matcher", Path.home() / "Resume-Matcher"]
    return next((p for p in cands if (p / "docker-compose.yml").exists()), None)


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def docker_ok() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def start_docker(wait_s: int = 120) -> bool:
    if docker_ok():
        return True
    try:
        if osutil.IS_MAC:
            subprocess.run(["open", "-ga", "Docker"], capture_output=True)
        elif osutil.IS_WIN:
            exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "Docker Desktop.exe"
            if exe.exists():
                subprocess.Popen([str(exe)], **osutil.detached())
    except OSError:
        pass
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if docker_ok():
            return True
        time.sleep(5)
    return False


def _compose_env() -> dict:
    exports = os.path.expanduser(str(config.load("resume_matcher").get("exports_dir") or osutil.home_desktop() / "Resume Matcher"))
    Path(exports).mkdir(parents=True, exist_ok=True)
    return {**os.environ, "RESUME_EXPORTS_DIR": exports}


def install(path: str | None = None) -> str:
    """Clone the Resume Matcher fork (if needed) and start it in Docker (first build takes a few minutes)."""
    if not shutil.which("docker"):
        return ("Docker isn't installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), "
                "start it once, then run this again.")
    if not start_docker():
        return "Docker Desktop doesn't answer — start it, wait until it says 'running', then run this again."
    repo = Path(os.path.expanduser(path)) if path else (repo_path() or config.ROOT.parent / "Resume-Matcher")
    if not (repo / "docker-compose.yml").exists():
        if not shutil.which("git"):
            return "git isn't installed (https://git-scm.com) — install it and run this again."
        # Windows: keep Linux line endings — the files run inside Linux containers
        args = ["git", "clone"] + (["-c", "core.autocrlf=false"] if osutil.IS_WIN else []) + [FORK_URL, str(repo)]
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode != 0:
            return f"Couldn't clone {FORK_URL}: {r.stderr[-300:]}"
    save_machine(resume_matcher_repo=str(repo))
    files = ["-f", "docker-compose.yml"] + (["-f", "docker-compose.dev.yml"] if (repo / "docker-compose.dev.yml").exists() else [])
    r = subprocess.run(["docker", "compose", *files, "up", "-d", "--build"], cwd=repo, env=_compose_env(),
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        return f"docker compose failed:\n{(r.stderr or r.stdout)[-800:]}"
    ok = _wait_healthy(config.load("resume_matcher").get("base_url", "http://localhost:8000"))
    return (f"✓ Resume Matcher is running — open {config.load('resume_matcher').get('dashboard_url', 'http://localhost:3000')}, "
            "set its AI model in Settings, and upload your master CV(s)." if ok else
            "Resume Matcher was started but doesn't answer yet — give it a minute (first start builds the app).")


def _wait_healthy(base: str, wait_s: int = 300) -> bool:
    import httpx
    t0 = time.time()
    while time.time() - t0 < wait_s:
        try:
            if httpx.get(f"{base}/api/v1/health", timeout=3).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(4)
    return False


def _bridge() -> str:
    """The fork's Claude/Gemini CLI bridge on :11435 (Resume Matcher's AI goes through your subscriptions)."""
    repo = repo_path()
    if not repo or _port_open(BRIDGE_PORT):
        return ""
    script = repo / ".app-launcher" / "claude-bridge.py"
    if not script.exists():
        return ""
    venv_py = repo / "apps" / "backend" / ".venv" / ("Scripts/python.exe" if osutil.IS_WIN else "bin/python")
    py = str(venv_py if venv_py.exists() else sys.executable)
    log = config.SHARED_DATA_DIR / "logs" / "resume-matcher-bridge.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([py, str(script)], stdout=open(log, "a"), stderr=subprocess.STDOUT, **osutil.detached())
    return "bridge started"


def ensure() -> str:
    """At login + every 15 min: Docker up, every profile's Resume Matcher container started, the AI bridge running."""
    if osutil.IS_MAC:
        try:
            from .llm.claude_cli import repair_link
            repair_link()
        except Exception:
            pass
    if not shutil.which("docker"):
        return "Docker isn't installed — Resume Matcher can't run."
    if not start_docker():
        return "Docker Desktop isn't running."
    names = [n for n in subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()
             if n == MAIN or n.startswith(MAIN + "-")]
    for n in names:
        subprocess.run(["docker", "start", n], capture_output=True, timeout=120)
    b = _bridge()
    return f"Resume Matcher containers: {', '.join(names) or 'none yet (run: jobagent rm install)'}" + (f" · {b}" if b else "")


# ---------------------------------------------------------------- master CVs
FAMILIES = {"analyst": "Analyst / BI / data roles", "developer": "Software developer roles", "ai": "AI / ML roles",
            "sap": "SAP roles (optional)"}


def resumes() -> list[dict]:
    import httpx
    base = config.load("resume_matcher").get("base_url", "http://localhost:8000")
    r = httpx.get(f"{base}/api/v1/resumes/list", params={"include_master": "true"}, timeout=10)
    r.raise_for_status()
    items = r.json().get("data") or []
    masters = [x for x in items if x.get("is_master")]
    return masters or [x for x in items if not x.get("parent_id")]


def set_masters(choice: dict[str, str], labels: dict[str, str] | None = None) -> Path:
    path = config.config_path("resume_matcher")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data = data or {}
    data["masters"] = {k: {"resume_id": v, "label": (labels or {}).get(k, k)} for k, v in choice.items() if v}
    if data["masters"] and data.get("default_master") not in data["masters"]:
        data["default_master"] = next(iter(data["masters"]))
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    config.load.cache_clear()
    return path


def choose_masters_interactive() -> str:
    try:
        items = resumes()
    except Exception as exc:
        return f"Resume Matcher isn't reachable ({str(exc)[:80]}) — start it first (jobagent rm ensure)."
    if not items:
        return "No CVs in Resume Matcher yet — upload your master CV(s) there first, then run: jobagent rm masters"
    print("\nYour CVs in Resume Matcher:")
    for i, x in enumerate(items, 1):
        print(f"  {i}. {x.get('title') or x.get('filename')}")
    choice, labels = {}, {}
    for fam, what in FAMILIES.items():
        a = input(f"Which one for {what}? (number, Enter = none) ").strip()
        if a.isdigit() and 1 <= int(a) <= len(items):
            x = items[int(a) - 1]
            choice[fam], labels[fam] = x["resume_id"], f"{x.get('title') or x.get('filename')}"
    if not choice:
        return "No master CV chosen — run `jobagent rm masters` again when they're uploaded."
    return f"✓ Saved in {set_masters(choice, labels)}"
