"""👥 Profiles: each person's data, settings, Keychain items and Resume Matcher are kept apart; the first person's
folders never move. Each check runs Job Agent in a fresh process (paths are fixed per process) on a throw-away root."""
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

SRC = Path(__file__).parent.parent / "src"


def _py(root: Path, code: str, **env) -> dict:
    e = {**os.environ, "JOBAGENT_ROOT": str(root), "PYTHONPATH": str(SRC), "JOBAGENT_SANDBOX": "1", **env}
    e.pop("JOBAGENT_PROFILE", None) if "JOBAGENT_PROFILE" not in env else None
    e.pop("JOBAGENT_DB", None)
    out = subprocess.run([sys.executable, "-c", code], env=e, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "ja"
    (root / "config").mkdir(parents=True)
    for nm, data in {"profile": {"first_name": "Alex", "last_name": "Muster", "country": "Germany"},
                     "resume_matcher": {"base_url": "http://localhost:8000", "dashboard_url": "http://localhost:3000",
                                        "exports_dir": "~/Desktop/Resume Matcher", "timeout_s": 600,
                                        "masters": {"analyst": {"resume_id": "aaa"}}, "default_master": "analyst"},
                     "search_terms": {"roles": {"data_analyst": {"master": "analyst", "en": ["data analyst"]}}},
                     "rules": {"blacklist": ["badco"], "caps": {"tailor_parallel": 1}},
                     "models": {"tasks": {}}, "remote": {"x": 1}}.items():
        (root / "config" / f"{nm}.yaml").write_text(yaml.safe_dump(data))
    (root / "profile").mkdir()
    (root / "profile" / "answer_bank.yaml").write_text("x: 1\n")
    return root


PATHS = ("from jobagent import config, secrets, profiles; import json; "
         "print(json.dumps({'id': config.PROFILE_ID, 'data': str(config.DATA_DIR), 'db': str(config.DB_PATH), "
         "'profile': str(config.PROFILE_DIR), 'out': str(config.OUTPUT_DIR), 'rm': config.load('resume_matcher'), "
         "'remote': str(config.config_path('remote')), 'logs': str(config.SHARED_DATA_DIR), "
         "'gmail': secrets.key('google_oauth_token'), 'gemini': secrets.key('gemini_api_key')}))")


def test_without_profiles_everything_stays_where_it_was(tmp_path):
    root = _root(tmp_path)
    p = _py(root, PATHS)
    assert p["data"] == str(root / "data") and p["db"] == str(root / "data" / "jobagent.db")
    assert p["profile"] == str(root / "profile") and p["rm"]["masters"]["analyst"]["resume_id"] == "aaa"
    assert p["gmail"] == "google_oauth_token"


def test_a_second_person_is_kept_apart(tmp_path):
    root = _root(tmp_path)
    made = _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.create('Sam Berger', start_rm=False)))")
    assert made["id"] == "sam" and Path(made["exports_dir"]).name == "Resume Matcher - Sam Berger"
    reg = yaml.safe_load((root / "config" / "profiles.yaml").read_text())
    assert reg["active"] == "alex" and reg["profiles"]["alex"]["root"] == "."              # the first person kept her folders
    assert reg["profiles"]["sam"] == {"name": "Sam Berger", "root": "profiles/sam"}
    d = _py(root, PATHS)                                                                      # still Alex by default
    assert d["id"] == "alex" and d["data"] == str(root / "data") and d["gmail"] == "google_oauth_token"
    a = _py(root, PATHS, JOBAGENT_PROFILE="sam")
    av = root / "profiles" / "sam"
    assert a["data"] == str(av / "data") and a["db"] == str(av / "data" / "jobagent.db") and a["profile"] == str(av / "profile")
    assert a["out"] == str(av / "output") and a["rm"]["masters"] == {}                         # never Alex's master CVs
    assert a["rm"]["base_url"] != "http://localhost:8000" and a["rm"]["container"] == "resume-matcher-sam"
    assert a["gmail"] == "google_oauth_token@sam" and a["gemini"] == "gemini_api_key"     # own Gmail, shared AI key
    assert a["remote"] == str(root / "config" / "remote.yaml") and a["logs"] == str(root / "data")   # app-wide stays shared
    prof = yaml.safe_load((av / "config" / "profile.yaml").read_text())
    assert prof["first_name"] == "Sam" and prof["last_name"] == "Berger"
    assert yaml.safe_load((av / "config" / "rules.yaml").read_text())["blacklist"] == []       # not Alex's muted companies
    st = _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.listing()))")
    by = {p["id"]: p for p in st}
    assert by["alex"]["ready"] and not by["sam"]["ready"]
    assert set(by["sam"]["missing"]) == {"answer bank", "master CVs"}
    # switching: active person changes; a fresh process works for them
    _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.use('sam', restart=False)))")
    assert _py(root, PATHS)["id"] == "sam"
    _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.use('alex', restart=False)))")
    assert _py(root, PATHS)["id"] == "alex"


def test_a_profile_without_master_cvs_says_so(tmp_path):
    root = _root(tmp_path)
    _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.create('Sam Berger', start_rm=False)))")
    r = _py(root, "from jobagent.resume_matcher import ResumeMatcher; import json\n"
                  "try:\n  ResumeMatcher().resolve_master_id('analyst'); print(json.dumps('no error'))\n"
                  "except Exception as e:\n  print(json.dumps(str(e)))", JOBAGENT_PROFILE="sam")
    assert "No analyst master CV for Sam Berger yet" in r


def test_scheduled_runs_go_through_every_ready_person(tmp_path):
    root = _root(tmp_path)
    _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.create('Sam Berger', start_rm=False)))")
    code = ("import json, subprocess, sys\nfrom jobagent import cli\ncalls = []\n"
            "subprocess.run = lambda cmd, env=None, **k: calls.append((cmd[3:], env.get('JOBAGENT_PROFILE'))) or type('R', (), {'returncode': 0})()\n"
            "rc = cli.main(['run', '--trigger', 'schedule', '--wait'])\nprint(json.dumps(calls))")
    calls = _py(root, code)
    assert calls == [[["run", "--trigger", "schedule", "--wait"], "alex"]]                  # Sam isn't set up yet: skipped


def test_two_people_never_share_a_profile_id(tmp_path):
    root = _root(tmp_path)
    _py(root, "from jobagent import profiles; import json; print(json.dumps(profiles.create('Sam Berger', start_rm=False)))")
    r = _py(root, "from jobagent import profiles; import json\ntry:\n  profiles.create('Sam K', start_rm=False); print(json.dumps('made'))\n"
                  "except ValueError as e:\n  print(json.dumps(str(e)))")
    assert "already a profile" in r
