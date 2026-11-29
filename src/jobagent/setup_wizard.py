"""`jobagent setup` — first-time setup on a new computer (macOS or Windows), in about 10 minutes.

Walks through: checks (Python, Playwright browser, Docker, git, Claude CLI) → your profile (name, contact, form
answers) → Gemini API key → Resume Matcher (install + master CVs) → job areas + location → Gmail (optional) →
Telegram (optional) → the Chrome extension → start at login. Every step can be skipped and run again later; keys go
to the system keychain (macOS Keychain / Windows Credential Manager), never into files.
"""
from __future__ import annotations

import getpass
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

import yaml

from . import config, osutil, secrets

Ask = Callable[[str], str]


def _yes(ask: Ask, q: str, default: bool = True) -> bool:
    a = ask(f"{q} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not a else a.startswith(("y", "j"))


def _field(ask: Ask, q: str, current: str = "") -> str:
    a = ask(f"{q}{f' [{current}]' if current else ''}: ").strip()
    return a or current


def _h(title: str) -> None:
    print(f"\n━━ {title} " + "━" * max(3, 60 - len(title)))


# ---------------------------------------------------------------- steps
def check_tools() -> dict[str, bool]:
    found = {"docker": bool(shutil.which("docker")), "git": bool(shutil.which("git")),
             "claude": bool(shutil.which("claude")) or (Path.home() / ".local" / "bin" / "claude").exists()}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            found["playwright"] = Path(p.chromium.executable_path).exists()
    except Exception:
        found["playwright"] = False
    return found


def step_tools(ask: Ask) -> None:
    _h("1/9 · Checking this computer")
    t = check_tools()
    print(f"  Python {sys.version.split()[0]} ✓ · {'macOS' if osutil.IS_MAC else 'Windows' if osutil.IS_WIN else 'Linux'}")
    if not t["playwright"] and _yes(ask, "  The browser Job Agent uses for forms isn't installed. Install it now (~150 MB)?"):
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"])
    for tool, why, url in (("docker", "runs Resume Matcher (CV tailoring)", "https://www.docker.com/products/docker-desktop/"),
                           ("git", "downloads Resume Matcher", "https://git-scm.com/downloads"),
                           ("claude", "optional: better answers/letters with your Claude subscription", "https://claude.com/claude-code")):
        print(f"  {'✓' if t[tool] else '✗'} {tool:<7} — {why}" + ("" if t[tool] else f"  → {url}"))


def step_profile(ask: Ask) -> dict:
    from . import profiles
    _h("2/9 · You")
    prof = config.load("profile") if config.config_path("profile").exists() else {}
    name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x)
    name = _field(ask, "  Your full name", name)
    while not name:
        name = _field(ask, "  Your full name (needed)")
    if not config.PROFILES_PATH.exists():
        profiles.ensure_registry(name)
    first, _, last = name.partition(" ")
    prof.update(first_name=first, last_name=last,
                email=_field(ask, "  Email for applications", prof.get("email", "")),
                linkedin=_field(ask, "  LinkedIn profile URL (Enter to skip)", prof.get("linkedin", "")),
                location_city=_field(ask, "  City you live in", prof.get("location_city", "")),
                country=_field(ask, "  Country", prof.get("country", "Germany")))
    p = config.ensure_personal("profile")
    p.write_text("# Personal facts used in forms (no secrets).\n" + yaml.safe_dump(prof, allow_unicode=True, sort_keys=False), encoding="utf-8")
    reg = profiles.registry()
    if config.PROFILE_ID in reg["profiles"] and reg["profiles"][config.PROFILE_ID].get("name") != name:
        reg["profiles"][config.PROFILE_ID]["name"] = name
        profiles._save(reg)
    config.load.cache_clear()
    return prof


def step_answers(ask: Ask, prof: dict) -> Path:
    from .profile_schema import ANSWER_BANK_PATH
    _h("3/9 · Answers for application forms (phone and address are only typed into forms — never sent to an AI)")
    src = ANSWER_BANK_PATH if ANSWER_BANK_PATH.exists() else config.EXAMPLES_DIR / "answer_bank.yaml"
    bank = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
    bank["phone"] = _field(ask, "  Phone (with country code)", bank.get("phone", ""))
    bank["street_address"] = _field(ask, "  Street and number", bank.get("street_address", ""))
    bank["postal_code"] = _field(ask, "  Postal code", str(bank.get("postal_code") or ""))
    bank["city"] = _field(ask, "  City", bank.get("city") or prof.get("location_city", ""))
    bank["nationality"] = _field(ask, "  Nationality", bank.get("nationality", ""))
    bank["work_permit"] = _field(ask, "  Work permit (e.g. EU citizen / Blue Card)", bank.get("work_permit", ""))
    bank["needs_visa_sponsorship"] = _yes(ask, "  Do you need visa sponsorship?", bool(bank.get("needs_visa_sponsorship")))
    bank["earliest_start"] = _field(ask, "  Earliest start (immediately or YYYY-MM-DD)", bank.get("earliest_start", "immediately"))
    bank["notice_period"] = _field(ask, "  Notice period", bank.get("notice_period", "none"))
    sal = bank.get("salary") or {}
    raw = _field(ask, "  Expected salary, EUR gross per year", str(sal.get("expected_eur_gross_year") or ""))
    digits = "".join(ch for ch in raw if ch.isdigit())
    sal["expected_eur_gross_year"] = int(digits) if digits else 50000
    bank["salary"] = {**sal, "negotiable": sal.get("negotiable", True)}
    if prof.get("linkedin"):
        bank.setdefault("links", {})["linkedin"] = prof["linkedin"]
    ANSWER_BANK_PATH.parent.mkdir(parents=True, exist_ok=True)
    ANSWER_BANK_PATH.write_text("# Facts for application forms (edit more in the dashboard: Settings → Form answers)\n"
                                + yaml.safe_dump(bank, allow_unicode=True, sort_keys=False), encoding="utf-8")
    print(f"  ✓ saved — more answers are learned as you fill forms")
    return ANSWER_BANK_PATH


def step_keys(ask: Ask, secret_input: Callable[[str], str]) -> None:
    _h("4/9 · AI key (free)")
    have = bool(secrets.get("gemini_api_key"))
    print("  Job Agent reads and scores job ads with Google Gemini's free tier.")
    print("  Get a key at https://aistudio.google.com/apikey (Google account → Create API key).")
    if not have or _yes(ask, "  A key is saved already. Replace it?", False):
        k = secret_input("  Paste your Gemini API key (Enter to skip): ").strip()
        if k:
            secrets.put("gemini_api_key", k)
            print("  ✓ saved in your system keychain")
    if shutil.which("claude"):
        print("  ✓ Claude Code CLI found — it's used for the best-quality steps with your Claude subscription.")
    else:
        print("  ℹ️  Optional: install Claude Code (https://claude.com/claude-code) and sign in — then Job Agent can use it.")


def step_resume_matcher(ask: Ask) -> None:
    from . import rm_setup
    _h("5/9 · Resume Matcher (tailors your CV + cover letter per job)")
    if not rm_setup.repo_path():
        if _yes(ask, "  Install Resume Matcher now (git clone + Docker, first start takes a few minutes)?"):
            print("  " + rm_setup.install())
        else:
            print("  Later: uv run jobagent rm install")
            return
    else:
        print("  " + rm_setup.ensure())
    url = config.load("resume_matcher").get("dashboard_url", "http://localhost:3000")
    print(f"  Open {url}: in Settings choose its AI model (e.g. Gemini with your key), then upload your master CV(s)")
    print("  — one per kind of job you apply for (analyst / developer / AI…). Mark them as master CVs.")
    if _yes(ask, "  Are your master CVs uploaded? Choose them now?", False):
        print("  " + rm_setup.choose_masters_interactive())
    else:
        print("  Later: uv run jobagent rm masters")


def step_search(ask: Ask) -> None:
    from .master_select import normalise_roles
    from .settings_store import save_search_roles
    _h("6/9 · Which jobs to look for")
    print("  Job areas: analyst (data / BI / business), ai (ML / AI), developer (software) — or all")
    roles = _field(ask, "  Your areas, comma-separated", "all")
    print(f"  ✓ {', '.join(save_search_roles(normalise_roles(roles)))} · edit titles and filters in Settings later")


def step_gmail(ask: Ask) -> None:
    _h("7/9 · Gmail (optional: sends applications by email, reads replies, follow-ups)")
    if secrets.get("google_oauth_token") and not _yes(ask, "  Gmail is connected already. Connect again?", False):
        return
    if not _yes(ask, "  Connect Gmail now?", False):
        print("  Later: uv run jobagent gmail auth --client-secret <file>")
        return
    print("  1. https://console.cloud.google.com → new project → APIs & Services → enable 'Gmail API'")
    print("  2. OAuth consent screen: External, add yourself as test user")
    print("  3. Credentials → Create credentials → OAuth client ID → Desktop app → Download JSON")
    path = _field(ask, "  Path of the downloaded JSON file")
    if path and Path(path.strip('"')).expanduser().exists():
        from .tracking import gmail_client
        try:
            print("  ✓ connected:", gmail_client.authorize(str(Path(path.strip('"')).expanduser())))
        except Exception as exc:
            print(f"  ✗ {exc}")
    elif path:
        print("  ✗ file not found — run `uv run jobagent gmail auth --client-secret <file>` later")


def step_telegram(ask: Ask) -> None:
    from .bot import notify
    _h("8/9 · Telegram (optional: approve applications from your phone)")
    if _yes(ask, "  Use Telegram?", False):
        print("  1. In Telegram, talk to @BotFather → /newbot → copy the token")
        print("  2. uv run jobagent secret set telegram_bot_token   then   uv run jobagent telegram setup")
        notify.set_off(False)
    else:
        notify.set_off(True)
        print("  Off — everything works from the dashboard (and the phone through Tailscale, if you want).")


def step_extension(ask: Ask) -> None:
    from . import phonefill
    _h("9/9 · Chrome extension (fills forms on any job site, makes a CV for the job you're looking at)")
    print(f"  1. Chrome → chrome://extensions → turn on Developer mode (top right)")
    print(f"  2. Load unpacked → choose the folder: {config.ROOT / 'chrome-extension'}")
    print(f"  3. Click the Job Agent icon and paste this pairing code: {phonefill.token()}")
    if _yes(ask, "\n  Put a 'Job Agent' icon on your Desktop?"):
        from . import shortcut
        print("  " + shortcut.create())
    if _yes(ask, "  Start Job Agent at login + run job searches at 07:00 and 13:00 by themselves?"):
        from . import services
        print(services.install())


def run(ask: Ask | None = None, secret_input: Callable[[str], str] | None = None, steps: list[str] | None = None) -> int:
    ask = ask or input
    secret_input = secret_input or getpass.getpass
    print("👋 Job Agent setup — every step can be skipped (Enter) and run again later with `uv run jobagent setup`.")
    todo = steps or ["tools", "profile", "answers", "keys", "rm", "search", "gmail", "telegram", "extension"]
    prof: dict = config.load("profile") if config.config_path("profile").exists() else {}
    for st in todo:
        try:
            if st == "tools":
                step_tools(ask)
            elif st == "profile":
                prof = step_profile(ask)
            elif st == "answers":
                step_answers(ask, prof)
            elif st == "keys":
                step_keys(ask, secret_input)
            elif st == "rm":
                step_resume_matcher(ask)
            elif st == "search":
                step_search(ask)
            elif st == "gmail":
                step_gmail(ask)
            elif st == "telegram":
                step_telegram(ask)
            elif st == "extension":
                step_extension(ask)
        except (KeyboardInterrupt, EOFError):
            print("\nStopped — run `uv run jobagent setup` to continue.")
            return 1
    print("\n✅ Done. Open the dashboard:  uv run jobagent ui   (check everything:  uv run jobagent doctor)")
    return 0
