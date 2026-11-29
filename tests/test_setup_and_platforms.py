"""A fresh copy on someone else's computer: setup asks for their details and writes only their own files; background
services are made for macOS (launchd) and Windows (Task Scheduler); OS helpers never break on another OS."""
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent


def _fresh(tmp_path: Path) -> Path:
    """A copy of the repo's shared config (what's in git) — no personal files."""
    root = tmp_path / "clone"
    (root / "config").mkdir(parents=True)
    for f in (ROOT / "config").iterdir():
        if f.name in ("models.yaml", "companies_seed.csv", "portals_manual.yaml"):
            (root / "config" / f.name).write_bytes(f.read_bytes())
    (root / "config" / "examples").mkdir()
    for f in (ROOT / "config" / "examples").iterdir():
        (root / "config" / "examples" / f.name).write_bytes(f.read_bytes())
    (root / "chrome-extension").mkdir()
    return root


def _run(root: Path, code: str) -> str:
    env = {**os.environ, "JOBAGENT_ROOT": str(root), "PYTHONPATH": str(ROOT / "src"), "JOBAGENT_SANDBOX": "1"}
    for k in ("JOBAGENT_PROFILE", "JOBAGENT_DB"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


def test_fresh_clone_works_before_setup(tmp_path):
    root = _fresh(tmp_path)
    out = _run(root, "from jobagent import config; import json; print(json.dumps({'rm': config.load('resume_matcher'), "
                     "'rules': bool(config.rules()), 'roles': bool(config.search_terms())}))")
    d = json.loads(out.strip().splitlines()[-1])
    assert d["rm"]["masters"] == {} and d["rules"] and d["roles"]                # templates, no one else's data


def test_setup_writes_only_the_new_persons_files(tmp_path):
    root = _fresh(tmp_path)
    answers = ["Sam Berger", "sam@example.com", "", "Berlin", "Germany",            # profile
               "+49 30 123", "Hauptstr. 1", "10115", "", "German", "EU citizen", "n", "immediately", "none", "55.000",
               "analyst, ai"]                                                         # answers + search
    code = ("import json\nfrom jobagent import setup_wizard\nA = %r\nit = iter(A)\n"
            "rc = setup_wizard.run(ask=lambda q: next(it), secret_input=lambda q: '', steps=['profile', 'answers', 'search'])\n"
            "print(rc)") % answers
    out = _run(root, code)
    assert out.strip().splitlines()[-1] == "0"
    prof = yaml.safe_load((root / "config" / "profile.yaml").read_text())
    assert prof["first_name"] == "Sam" and prof["last_name"] == "Berger" and prof["email"] == "sam@example.com"
    bank = yaml.safe_load((root / "profile" / "answer_bank.yaml").read_text())
    assert bank["phone"] == "+49 30 123" and bank["city"] == "Berlin" and bank["salary"]["expected_eur_gross_year"] == 55000
    reg = yaml.safe_load((root / "config" / "profiles.yaml").read_text())
    assert reg == {"active": "sam", "profiles": {"sam": {"name": "Sam Berger", "root": "."}}}
    assert (root / "config" / "rules.yaml").exists()                                  # own copy, made from the template
    assert not (root / "config" / "resume_matcher.yaml").exists() or "masters" in (root / "config" / "resume_matcher.yaml").read_text()


def test_windows_gets_scheduled_tasks(monkeypatch, tmp_path):
    from jobagent import osutil, services
    monkeypatch.setattr(osutil, "IS_WIN", True)
    monkeypatch.setattr(osutil, "IS_MAC", False)
    monkeypatch.setattr(services, "WIN_DIR", tmp_path / "windows")
    monkeypatch.setattr(services, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(services.secrets, "get", lambda k: None)                       # no Telegram → no bot task
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    calls, started = [], []
    monkeypatch.setattr(services, "_schtasks", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(services.subprocess, "Popen", lambda args, **k: started.append(args))
    monkeypatch.setattr(osutil, "detached", lambda: {})
    out = services.install()
    made = {c[c.index("/TN") + 1]: c for c in calls if c[0] == "/Create"}
    assert set(made) == {"JobAgent\\resumematcher", "JobAgent\\run 07", "JobAgent\\run 13",
                         "JobAgent\\gmail", "JobAgent\\weekly", "JobAgent\\backup"}
    assert not any("ONLOGON" in c for c in calls)                                       # would need admin rights
    assert "13:00" in made["JobAgent\\run 13"]
    startup = tmp_path / "AppData" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    assert (startup / "JobAgent ui.vbs").exists() and (startup / "JobAgent resumematcher.vbs").exists()
    assert any(str(a[-1]).endswith("ui.vbs") for a in started)                           # started now, too
    assert services.installed("ui")
    services.uninstall()
    assert not (startup / "JobAgent ui.vbs").exists()
    vbs = (tmp_path / "windows" / "run.vbs").read_text()
    cmd = (tmp_path / "windows" / "run.cmd").read_text()
    assert "run.cmd" in vbs and ", 0, False" in vbs                                    # hidden window
    assert "run --trigger schedule --wait" in cmd and "JOBAGENT_SCHEDULED=1" in cmd
    assert "JOBAGENT_SCHEDULED" not in (tmp_path / "windows" / "ui.cmd").read_text()
    assert "✓ ui" in out


def test_os_helpers(monkeypatch):
    from jobagent import osutil
    assert osutil.pid_alive(os.getpid()) and not osutil.pid_alive(999999)
    assert "start_new_session" in osutil.detached() or "creationflags" in osutil.detached()
    monkeypatch.delenv("JOBAGENT_SUPERVISED", raising=False)
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert osutil.restart() is False                                                    # nobody to restart us: don't exit
    assert osutil.venv_bin("jobagent").name in ("jobagent", "jobagent.exe")


def test_shared_android_app_asks_for_the_address():
    """The shared phone app has no address built in: it shows setup.html, saves a valid https address, and offers
    "Change the address" on the can't-reach page."""
    main = (ROOT / "android" / "src" / "local" / "jobagent" / "app" / "MainActivity.java").read_text()
    assert 'getString("server_url"' in main and "setup.html" in main and "public boolean setServer" in main
    assert '!"https".equals(p.getScheme())' in main                                 # only https addresses
    setup = (ROOT / "android" / "assets" / "setup.html").read_text()
    offline = (ROOT / "android" / "assets" / "offline.html").read_text()
    assert "JobAgentApp.setServer" in setup and "jobagent remote setup" in setup
    assert "changeServer" in offline and "Mac" not in offline
