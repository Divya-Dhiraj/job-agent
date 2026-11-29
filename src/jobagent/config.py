"""Load YAML config files and resolve project paths — for the active profile (person).

Job Agent can hold several people (profiles). Each has its own data + database, profile (answer bank, documents),
output, personal config files (details, Resume Matcher masters, search roles, rules) and personal Keychain items.
Which one a process works for is decided once, when it starts: JOBAGENT_PROFILE (scheduled runs loop over profiles
this way) or `active:` in config/profiles.yaml (switching in the dashboard writes it and restarts the dashboard).

The first profile keeps the original folders (root "."), so nothing of hers ever moved: data/, profile/, output/,
config/*.yaml. Other profiles live under profiles/<id>/ with the same layout. App-wide things (logs, the phone app
builds, models.yaml, remote.yaml, the company seed list) stay shared in the original folders.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("JOBAGENT_ROOT", Path(__file__).resolve().parents[2]))
SHARED_CONFIG_DIR = ROOT / "config"
SHARED_DATA_DIR = ROOT / "data"          # logs, phone app builds, launchd
SHARED_OUTPUT_DIR = ROOT / "output"      # JobAgent.apk
PROFILES_PATH = SHARED_CONFIG_DIR / "profiles.yaml"
PERSONAL_CONFIGS = ("profile", "resume_matcher", "search_terms", "rules")
DEFAULT_PROFILES = {"active": "default", "profiles": {"default": {"name": "", "root": "."}}}


def profiles() -> dict[str, Any]:
    """The profile registry (config/profiles.yaml); one profile at the original folders if it doesn't exist yet."""
    try:
        data = yaml.safe_load(PROFILES_PATH.read_text(encoding="utf-8")) or {}
    except OSError:
        data = {}
    if not data.get("profiles"):
        return {**DEFAULT_PROFILES, "profiles": dict(DEFAULT_PROFILES["profiles"])}
    data.setdefault("active", next(iter(data["profiles"])))
    return data


def _resolve(pid: str | None = None) -> tuple[str, dict, Path]:
    reg = profiles()
    pid = pid or os.environ.get("JOBAGENT_PROFILE") or reg["active"]
    if pid not in reg["profiles"]:
        pid = reg["active"] if reg["active"] in reg["profiles"] else next(iter(reg["profiles"]))
    p = reg["profiles"][pid] or {}
    return pid, p, (ROOT / (p.get("root") or ".")).resolve()


PROFILE_ID, PROFILE, PROFILE_ROOT = _resolve()
PROFILE_NAME: str = PROFILE.get("name") or ""
IS_ORIGINAL = PROFILE_ROOT == ROOT.resolve()
CONFIG_DIR = SHARED_CONFIG_DIR if IS_ORIGINAL else PROFILE_ROOT / "config"     # personal config files
PROFILE_DIR = PROFILE_ROOT / "profile"
DATA_DIR = PROFILE_ROOT / "data"
OUTPUT_DIR = PROFILE_ROOT / "output"
DB_PATH = Path(os.environ.get("JOBAGENT_DB", DATA_DIR / "jobagent.db"))


def config_path(name: str) -> Path:
    """Personal files from the profile's config folder (never another person's), shared ones from config/."""
    return (CONFIG_DIR if name in PERSONAL_CONFIGS else SHARED_CONFIG_DIR) / f"{name}.yaml"


EXAMPLES_DIR = SHARED_CONFIG_DIR / "examples"     # templates in git; your own files are made from them by setup


def ensure_personal(name: str) -> Path:
    """The profile's own config file — created from the template the first time (before you change it)."""
    p = config_path(name)
    if not p.exists() and (EXAMPLES_DIR / f"{name}.yaml").exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text((EXAMPLES_DIR / f"{name}.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    return p


@lru_cache
def load(name: str) -> dict[str, Any]:
    """Load the profile's / shared config/<name>.yaml (cached). A fresh copy of Job Agent that hasn't been set up
    yet reads the templates in config/examples/ (never another person's files)."""
    p = config_path(name)
    if not p.exists() and (EXAMPLES_DIR / f"{name}.yaml").exists():
        p = EXAMPLES_DIR / f"{name}.yaml"
    with p.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def models() -> dict[str, Any]:
    return load("models")


def rules() -> dict[str, Any]:
    return load("rules")


def search_terms() -> dict[str, Any]:
    return load("search_terms")


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:30] or "profile"
