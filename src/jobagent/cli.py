"""`jobagent` command line."""
from __future__ import annotations

import argparse
import getpass
import sys

import httpx

from . import config, db, secrets
from .llm.router import LLMFlagged, run_task
from .schemas import Ping

OK, FAIL, WARN = "\033[32mOK\033[0m", "\033[31mFAIL\033[0m", "\033[33mWARN\033[0m"


def _check(label: str, fn) -> bool:
    try:
        detail = fn()
        print(f"  {label:<16} {OK}  {detail or ''}")
        return True
    except Exception as exc:  # report, don't crash
        print(f"  {label:<16} {FAIL}  {exc}")
        return False


def _config() -> str:
    for name in ("models", "rules", "search_terms", "profile", "resume_matcher"):
        config.load(name)
    tasks = config.models()["tasks"]
    return f"{len(tasks)} LLM tasks routed"


def _db() -> str:
    from sqlalchemy import inspect
    eng = db.init_db()
    tables = inspect(eng).get_table_names()
    return f"{config.DB_PATH.relative_to(config.ROOT)} ({len(tables)} tables)"


def _llm(task: str) -> str:
    def fn() -> str:
        try:
            obj, model = run_task(task, 'Return {"ok": true, "echo": "pong"}.', Ping)
        except LLMFlagged as exc:
            raise RuntimeError("; ".join(exc.attempts)) from None
        if not (obj.ok and obj.echo.lower() == "pong"):
            raise RuntimeError(f"unexpected reply {obj}")
        return model
    return fn


def _resume_matcher() -> str:
    from .resume_matcher import ResumeMatcher, settings
    rm = ResumeMatcher()
    rm.health()
    found = []
    for family in settings()["masters"]:
        cv = rm.base_cv(family)
        found.append(f"{family}={len(cv.data.get('workExperience') or [])} jobs")
    return "3 base CVs readable: " + ", ".join(found)


def _warn(label: str, fn) -> None:
    try:
        print(f"  {label:<16} {OK}  {fn() or ''}")
    except Exception as exc:
        print(f"  {label:<16} {WARN}  {exc}")


def _bridge() -> str:
    r = httpx.get("http://127.0.0.1:11435/health", timeout=5)
    r.raise_for_status()
    return f"LLM bridge up (claude {r.json().get('claude_version', '?')})"


def _telegram() -> str:
    from .bot import notify
    if not notify.configured():
        raise RuntimeError("not set up — jobagent secret set telegram_bot_token, then jobagent telegram setup")
    return "token + chat id in Keychain"


def _gmail() -> str:
    from .tracking import gmail_client
    if not gmail_client.configured():
        raise RuntimeError("not connected — jobagent gmail auth --client-secret <file>")
    return gmail_client.my_address().split("@")[0][:2] + "…@" + gmail_client.my_address().split("@")[1]


def _answer_bank() -> str:
    from .profile_schema import load_answer_bank
    load_answer_bank()
    return "profile/answer_bank.yaml valid"


def _playwright() -> str:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        p.chromium.launch(headless=True).close()
    return "chromium installed"


def _portals() -> str:
    from sqlmodel import func, select
    from .models import Company
    with db.session() as s:
        n = s.exec(select(func.count()).select_from(Company).where(Company.status == "active")).one()
    if n < 200:
        raise RuntimeError(f"{n} active portals (target 200)")
    return f"{n} active portals"


def cmd_doctor(_: argparse.Namespace) -> int:
    print("jobagent doctor")
    results = [
        _check("Config", _config),
        _check("DB", _db),
        _check("Gemini", _llm("doctor")),
        _check("Claude CLI", _llm("doctor_claude")),
        _check("Resume Matcher", _resume_matcher),
    ]
    print("  — needed for the full system —")
    for label, fn in [("RM LLM bridge", _bridge), ("Telegram", _telegram), ("Gmail", _gmail),
                      ("Answer bank", _answer_bank), ("Playwright", _playwright), ("Portals", _portals)]:
        _warn(label, fn)
    return 0 if all(results) else 1


def cmd_secret(args: argparse.Namespace) -> int:
    if args.action == "set":
        value = getpass.getpass(f"Value for {args.name} (input hidden): ").strip()
        if not value:
            print("Nothing entered; unchanged.")
            return 1
        secrets.put(args.name, value)
        print(f"Saved '{args.name}' to Keychain (service '{secrets.SERVICE}').")
    elif args.action == "check":
        for name in secrets.KNOWN:
            print(f"  {name:<20} {'set' if secrets.get(name) else 'missing'}")
    elif args.action == "delete":
        secrets.delete(args.name)
        print(f"Deleted '{args.name}'.")
    return 0


def cmd_companies(args: argparse.Namespace) -> int:
    import asyncio
    from . import companies
    if args.action == "seed":
        asyncio.run(companies.seed(limit=args.limit, only_missing=not args.all))
        print(f"Coverage report: {companies.write_report()}")
    elif args.action == "report":
        print(companies.write_report())
    elif args.action == "manual":
        print("wired:", ", ".join(companies.apply_manual()))
    elif args.action == "verify":
        res = asyncio.run(companies.verify())
        print(f"ok {res['ok']}, dropped {len(res['dropped'])}: {', '.join(res['dropped'])}")
        print(f"fetch failures ({len(res['failed'])}): {', '.join(res['failed'])}")
    elif args.action == "discover":
        from .discover import bootstrap
        added = asyncio.run(bootstrap(days=args.days, max_new=args.limit or 200))
        print(f"added {len(added)} portals:", ", ".join(added))
        print(f"Coverage report: {companies.write_report()}")
    elif args.action == "add":
        c = asyncio.run(companies.add_from_url(args.url, args.name))
        print(f"Added {c.name}: {c.ats_type} {c.ats_id or c.feed_url}" if c else "No ATS found at that URL.")
        return 0 if c else 1
    return 0


def _prompt_roles_interactive() -> list[str]:
    from .master_select import FAMILY_LABELS, normalise_roles
    from .settings_store import get_search_roles
    last = get_search_roles()
    last_label = ", ".join(FAMILY_LABELS[r] for r in last)
    print("\n🔎 Which job areas would you like to search?")
    print("  [1] 📊 Analyst roles only")
    print("  [2] 🤖 AI & ML roles only")
    print("  [3] 💻 Developer roles only")
    print("  [4] ✅ All three (Analyst, AI & Developer)")
    print("  Or type any combination (e.g. analyst,ai  or  analyst,developer)")
    raw = input(f"Selection [Enter = {last_label}]: ").strip().lower()
    if not raw:
        return last
    shortcuts = {"1": ["analyst"], "2": ["ai"], "3": ["developer"], "4": ["analyst", "ai", "developer"]}
    return shortcuts.get(raw) or normalise_roles(raw)


def cmd_run(args: argparse.Namespace) -> int:
    import asyncio
    import logging
    from . import orchestrator
    from .master_select import normalise_roles
    from .settings_store import save_search_roles
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore", "telegram"):   # request URLs can contain secrets (Telegram bot key)
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if args.trigger == "schedule" and orchestrator.is_paused():
        print("Scheduled runs are paused (/resume on Telegram).")
        return 0
    roles: list[str] | None = None
    if getattr(args, "roles", None):
        roles = save_search_roles(normalise_roles(args.roles))
    elif args.trigger == "cli" and sys.stdin.isatty():
        roles = save_search_roles(_prompt_roles_interactive())
    try:
        run = asyncio.run(orchestrator.run_pipeline(args.trigger, args.scope, tailor=not args.no_tailor,
                                                    notify=not args.quiet, wait=args.wait, roles=roles))
    except orchestrator.RunInProgress:
        print("A run is already in progress.")
        return 2
    import json
    print(json.dumps(run.per_source_counts, indent=1, ensure_ascii=False))
    for err in run.errors or []:
        print("  !", str(err)[:300])
    return 0


def cmd_bot(_: argparse.Namespace) -> int:
    from .bot.telegram_bot import main as bot_main
    bot_main()
    return 0


def cmd_telegram(args: argparse.Namespace) -> int:
    from .bot import notify, telegram_bot
    if args.action == "setup":
        if not secrets.get("telegram_bot_token"):
            print("First save the token from @BotFather:  uv run jobagent secret set telegram_bot_token")
            return 1
        chat = telegram_bot.setup_pairing()
        print("Paired with chat", chat if chat else "— timed out, try again")
        return 0 if chat else 1
    notify.send("👋 Test message from your job agent.")
    print("sent")
    return 0


def cmd_gmail(args: argparse.Namespace) -> int:
    from .tracking import followups, gmail_client, gmail_poll
    if args.action == "auth":
        if not args.client_secret:
            print("Usage: jobagent gmail auth --client-secret ~/Downloads/client_secret_XXXX.json")
            return 1
        print("Authorized:", gmail_client.authorize(args.client_secret))
        return 0
    print("replies:", gmail_poll.poll())
    print("follow-ups:", followups.check())
    return 0


def cmd_weekly(_: argparse.Namespace) -> int:
    from .reports.weekly import weekly_report
    print(weekly_report())
    return 0


def cmd_backup(_: argparse.Namespace) -> int:
    from .reports.health import backup
    print(backup())
    return 0


def cmd_export(_: argparse.Namespace) -> int:
    from .reports.excel_export import export
    print(export())
    return 0


def cmd_try(args: argparse.Namespace) -> int:
    from .single import try_job
    res = try_job(args.url)
    for step in res.steps:
        print(" •", step)
    if res.error:
        print(" ✗", res.error)
    return 0 if res.status in ("awaiting_approval", "qa_failed") else 1


def cmd_ui(args: argparse.Namespace) -> int:
    """The dashboard. Runs the server under a small supervisor that starts it again when it asks to be restarted
    (switching profile, code updates) — the same on macOS, Windows and Linux."""
    import os
    import signal
    import subprocess
    import time
    from . import osutil
    if os.environ.get("JOBAGENT_SUPERVISED") == "1":
        from .ui.server import serve
        serve(open_browser=False)
        return 0
    port = int(os.environ.get("JOBAGENT_PORT", "8765"))     # the supervisor never imports the server itself
    url = f"http://127.0.0.1:{port}"

    def already_running() -> bool:
        try:
            return httpx.get(f"{url}/api/status", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False
    if already_running():
        if not args.no_open:
            osutil.open_url(url)
        return 0
    first, child = True, None

    def stop(*_):                    # launchd / Task Scheduler / Ctrl-C stops us: stop the server too
        if child and child.poll() is None:
            child.terminate()
        sys.exit(0)
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, stop)
        except (ValueError, OSError):
            pass
    while True:
        child = subprocess.Popen([sys.executable, "-m", "jobagent.cli", "ui", "--no-open"],
                                 env={**os.environ, "JOBAGENT_SUPERVISED": "1"})
        if first and not args.no_open:
            for _ in range(40):
                time.sleep(0.5)
                if already_running():
                    osutil.open_url(url)
                    break
        first = False
        try:
            code = child.wait()
        except KeyboardInterrupt:
            child.terminate()
            return 0
        if code != osutil.RESTART_CODE:
            return code
        time.sleep(1)


def cmd_launchd(args: argparse.Namespace) -> int:
    from . import services
    print(services.uninstall() if args.action == "uninstall" else services.install())
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    from . import rm_setup
    if args.action == "ensure":
        print(rm_setup.ensure())
        return 0
    if args.action == "install":
        print(rm_setup.install(args.path))
        return 0
    if args.action == "masters":
        print(rm_setup.choose_masters_interactive())
        return 0
    return 1


def cmd_remote(args: argparse.Namespace) -> int:
    from . import remote
    try:
        if args.action == "setup":
            from .launchd import install
            print(install(only=["com.jobagent.ui"]))  # the app must be running for the phone to reach it
            data = remote.setup()
            print(f"✓ Private link (only your Tailscale devices, signed in as {data['login']}):")
            print(f"  https://{data['host']}")
            print("  Restart the bot to get the 🌐 Open my app button:  uv run jobagent services install")
        elif args.action == "disable":
            remote.disable()
            print("Remote access turned off (the app is reachable on this Mac only).")
        else:
            s = remote.settings()
            print(f"Remote access: {'on — ' + remote.url() if remote.url() else 'off'}" + (f" (login {s.get('login')})" if s else ""))
            st = remote.status()
            print(f"Tailscale: {st.get('BackendState')} · this Mac = {(st.get('Self') or {}).get('DNSName', '').rstrip('.')}")
        return 0
    except remote.RemoteError as exc:
        print("✗", exc)
        return 1


def cmd_mobile(args: argparse.Namespace) -> int:
    from . import mobile
    if args.action == "ios-sim":
        try:
            app = mobile.build_ios("simulator")
        except mobile.BuildError as exc:
            print("✗", exc)
            return 1
        print(f"✓ Built {app} for the iPhone simulator.")
        return 0
    try:
        out = mobile.build_apk(shared=args.action == "apk-shared")
    except mobile.BuildError as exc:
        print("✗", exc)
        return 1
    print(f"✓ Built {out} ({out.stat().st_size // 1024} KB). Send it to your Android phone and open it to install.")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    from . import profiles
    if args.action == "list":
        for p in profiles.listing():
            mark = "▶" if p["active"] else " "
            print(f"{mark} {p['id']:<10} {p['name']:<24} {'ready' if p['ready'] else 'missing: ' + ', '.join(p['missing'])}"
                  f"   RM {p['rm_url'] or '-'}   folder {p['exports_dir'] or '-'}")
        return 0
    if args.action == "create":
        if not args.name:
            print('Usage: jobagent profile create "First Last"')
            return 1
        out = profiles.create(args.name, args.id)
        print(f"👥 Created {out['name']} ({out['id']}) in {out['root']}")
        print(f"   Resume Matcher: {out['rm_dashboard']} — {out.get('rm', {}).get('message', '')}")
        print(f"   CVs + letters go to {out['exports_dir']}")
        return 0
    if args.action == "use":
        print(profiles.use(args.name or "", restart=False)["message"])
        print("   (switching in the dashboard restarts it by itself; from here: restart `jobagent ui`)")
        return 0
    if args.action == "rm-start":
        print(profiles.start_resume_matcher(args.name or "")["message"])
        return 0
    return 1


# scheduled jobs (launchd) work for every profile that's set up: one process per person (paths are fixed per process)
FAN_OUT = {"run": "ready", "gmail": "ready", "weekly": "ready", "backup": "all"}


def _fan_out(argv: list[str], which: str) -> int:
    import os
    import subprocess
    from . import profiles
    rc = 0
    for p in profiles.listing():
        if which == "ready" and not p["ready"]:
            print(f"— {p['name']}: skipped ({', '.join(p['missing'])} missing)")
            continue
        print(f"— {p['name']}:", flush=True)
        r = subprocess.run([sys.executable, "-m", "jobagent.cli", *argv], env={**os.environ, "JOBAGENT_PROFILE": p["id"]})
        rc = rc or r.returncode
    return rc


def _scheduled(args: argparse.Namespace) -> bool:
    import os
    if os.environ.get("JOBAGENT_PROFILE") or not config.PROFILES_PATH.exists() or args.cmd not in FAN_OUT:
        return False
    if args.cmd == "run":
        return args.trigger == "schedule"
    if args.cmd == "gmail" and args.action != "poll":
        return False
    return (os.environ.get("XPC_SERVICE_NAME", "").startswith("com.jobagent.") or os.environ.get("JOBAGENT_SCHEDULED") == "1"
            or getattr(args, "all_profiles", False))


def _safe_console() -> None:
    """Windows consoles / log files may not take emoji: never crash on printing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")      # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    p = argparse.ArgumentParser(prog="jobagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check Gemini, Claude CLI, DB").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("secret", help="manage Keychain secrets")
    s.add_argument("action", choices=["set", "check", "delete"])
    s.add_argument("name", nargs="?", choices=secrets.KNOWN)
    s.set_defaults(fn=cmd_secret)
    c = sub.add_parser("companies", help="seed / report / add company portals")
    c.add_argument("action", choices=["seed", "report", "add", "discover", "verify", "manual"])
    c.add_argument("--days", type=int, default=7)
    c.add_argument("url", nargs="?")
    c.add_argument("--name")
    c.add_argument("--limit", type=int)
    c.add_argument("--all", action="store_true", help="re-detect companies that already have an ATS")
    c.set_defaults(fn=cmd_companies)
    r = sub.add_parser("run", help="run the pipeline once")
    r.add_argument("--trigger", default="cli", choices=["cli", "schedule", "telegram"])
    r.add_argument("--scope", default="all", choices=["all", "portals", "boards", "waiting"],
                   help="waiting = only check jobs already collected (no collecting)")
    r.add_argument("--roles", help="comma-separated job areas: analyst, ai, developer, or all")
    r.add_argument("--no-tailor", action="store_true")
    r.add_argument("--quiet", action="store_true", help="no Telegram digest")
    r.add_argument("--wait", action="store_true", help="wait for a running run instead of exiting")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("bot", help="run the Telegram bot (long polling)").set_defaults(fn=cmd_bot)
    t = sub.add_parser("telegram", help="pair the bot with your chat / send a test message")
    t.add_argument("action", choices=["setup", "test"])
    t.set_defaults(fn=cmd_telegram)
    g = sub.add_parser("gmail", help="connect Gmail / poll replies and follow-ups")
    g.add_argument("action", choices=["auth", "poll"])
    g.add_argument("--client-secret")
    g.set_defaults(fn=cmd_gmail)
    sub.add_parser("weekly", help="send the weekly report").set_defaults(fn=cmd_weekly)
    sub.add_parser("backup", help="back up the SQLite database").set_defaults(fn=cmd_backup)
    sub.add_parser("export", help="write the Excel tracker").set_defaults(fn=cmd_export)
    tr = sub.add_parser("try", help="run ONE job link through scoring + tailoring (for testing)")
    tr.add_argument("url")
    tr.set_defaults(fn=cmd_try)
    u = sub.add_parser("ui", help="open the Job Agent app (http://127.0.0.1:8765)")
    u.add_argument("--no-open", action="store_true", help="don't open the browser")
    u.set_defaults(fn=cmd_ui)
    for nm in ("services", "launchd"):     # "launchd" kept as the old name (macOS)
        l = sub.add_parser(nm, help="start Job Agent at login + scheduled searches (macOS launchd / Windows Task Scheduler)")
        l.add_argument("action", choices=["install", "uninstall"])
        l.set_defaults(fn=cmd_launchd)
    rmp = sub.add_parser("rm", help="Resume Matcher: install (clone + Docker), ensure running, choose master CVs")
    rmp.add_argument("action", choices=["install", "ensure", "masters"])
    rmp.add_argument("--path", help="install: where to clone it (default: next to this project)")
    rmp.set_defaults(fn=cmd_rm)
    sub.add_parser("setup", help="first-time setup: your profile, API keys, Gmail, Resume Matcher, extension")\
        .set_defaults(fn=lambda a: __import__("jobagent.setup_wizard", fromlist=["run"]).run())
    rm = sub.add_parser("remote", help="open the app from your phone, privately via Tailscale")
    rm.add_argument("action", choices=["setup", "status", "disable"])
    rm.set_defaults(fn=cmd_remote)
    mo = sub.add_parser("mobile", help="build your private phone app (Android .apk)")
    mo.add_argument("action", choices=["apk", "apk-shared", "ios-sim"],
                    help="apk: your own (address built in) · apk-shared: for anyone (asks for the address)")
    mo.set_defaults(fn=cmd_mobile)
    pr = sub.add_parser("profile", help="👥 people using this Job Agent: list / create / use / rm-start")
    pr.add_argument("action", choices=["list", "create", "use", "rm-start"])
    pr.add_argument("name", nargs="?", help='create: "First Last" · use / rm-start: the profile id')
    pr.add_argument("--id", help="create: a short id (default: the first name)")
    pr.set_defaults(fn=cmd_profile)
    for sp in (r, g, sub.choices["weekly"], sub.choices["backup"]):
        sp.add_argument("--all-profiles", action="store_true", help="once for every profile that's set up")
    args = p.parse_args(argv)
    if _scheduled(args):
        raw = [a for a in (argv if argv is not None else sys.argv[1:]) if a != "--all-profiles"]
        return _fan_out(raw, FAN_OUT[args.cmd])
    if args.cmd == "secret" and args.action in ("set", "delete") and not args.name:
        p.error(f"secret {args.action} needs a name: {', '.join(secrets.KNOWN)}")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
