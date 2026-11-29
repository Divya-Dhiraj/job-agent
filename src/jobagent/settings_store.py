"""Read/update user-facing settings (config/rules.yaml, comments preserved) and the answer bank.

Shared by the app (ui/server.py) and the Telegram bot so both edit the same files the same way.
"""
from __future__ import annotations

from typing import Any

import yaml

from . import config

LEVELS = ["A1", "A2", "B1", "B2", "C1", "C2", "native"]

SETTINGS: dict[str, tuple[str, ...]] = {
    "daily_applications": ("caps", "daily_applications"),
    "per_company_per_30_days": ("caps", "per_company_per_30_days"),
    "pretailor_top_n": ("caps", "pretailor_top_n"),
    "tier_a_min": ("scoring", "tier_a_min"),
    "tier_b_min": ("scoring", "tier_b_min"),
    "german_level": ("language", "german_level"),
    "reject_if_german_required_at_least": ("language", "reject_if_german_required_at_least"),
    "max_posted_age_hours": ("freshness", "max_posted_age_hours"),
    "skip_agencies": ("agencies", "skip"),
    "cities": ("location", "cities"),
    "allow_remote": ("location", "allow_remote"),
    "exclude_titles": ("title", "exclude"),
    "blacklist": ("blacklist",),
    "daily_goal_xp": ("game", "daily_goal_xp"),
    "search_roles": ("caps", "search_roles"),
    "tailor_language": ("tailor", "language"),
    "tailor_style": ("tailor", "style"),
    "tailor_stretch": ("tailor", "stretch"),
}
INT_KEYS = {"daily_applications", "per_company_per_30_days", "tier_a_min", "tier_b_min", "max_posted_age_hours",
            "pretailor_top_n", "daily_goal_xp"}

ZERO_OK = {"pretailor_top_n"}
TAILOR_CHOICES: dict[str, tuple[str, ...]] = {
    "tailor_language": ("auto", "en", "de"),
    "tailor_style": ("full", "keywords", "nudge"),
    "tailor_stretch": ("aggressive", "conservative"),
}
TAILOR_DEFAULTS: dict[str, str] = {
    "tailor_language": "auto",
    "tailor_style": "full",
    "tailor_stretch": "aggressive",
}

# What each setting means, in plain words (shown in the bot and the app as the "tooltip").
SETTING_INFO: dict[str, dict] = {
    "pretailor_top_n": {"title": "🗂 Prepared in advance", "unit": "jobs",
                        "help": "After each search I can prepare a tailored CV and cover letter for this many of the best "
                                "matches. 'Only when I click' makes nothing automatically — tap ✨ Prepare on a job or "
                                "➕ Prepare more when you want them (less load on Resume Matcher).",
                        "choices": [0, 5, 10, 15], "labels": {0: "Only when I click"}},
    "tailor_style": {"title": "🎯 Default tailoring style", "unit": "",
                     "help": "How much Resume Matcher rewrites your CV around each job ad by default.",
                     "choices": ["full", "keywords", "nudge"],
                     "labels": {"full": "🎯 Full tailor", "keywords": "🔑 Keywords", "nudge": "🪶 Light touch"}},
    "tailor_stretch": {"title": "💪 Default wording boldness", "unit": "",
                       "help": "How freely Resume Matcher translates your real experience into the job ad's terms.",
                       "choices": ["aggressive", "conservative"],
                       "labels": {"aggressive": "💪 Bolder", "conservative": "🛡 Strict"}},
    "tailor_language": {"title": "🌐 Default CV & letter language", "unit": "",
                        "help": "Default language for tailored CVs and cover letters (you can still override per job).",
                        "choices": ["auto", "en", "de"],
                        "labels": {"auto": "🔤 Same as job ad", "en": "🇬🇧 English", "de": "🇩🇪 Deutsch"}},
    "daily_applications": {"title": "📅 Most applications per day", "unit": "per day",
                           "help": "An upper limit: I never prepare more than this many applications in one day, "
                                   "even if you ask for more.", "choices": [5, 10, 15, 20, 30]},
    "tier_b_min": {"title": "⭐ Minimum match score", "unit": "of 100",
                   "help": "Jobs that score below this against your CV are skipped. Lower = more jobs but weaker matches; "
                           "higher = fewer, better matches.", "choices": [60, 65, 70, 75, 80]},
    "tier_a_min": {"title": "🏆 Strong match from", "unit": "of 100",
                   "help": "Jobs at or above this score are marked 🟢 strong and shown first. Must be above the minimum score.",
                   "choices": [80, 85, 90]},
    "per_company_per_30_days": {"title": "🏢 Most per company (30 days)", "unit": "applications",
                                "help": "How many different roles at the same company I prepare within 30 days.",
                                "choices": [1, 2, 3, 0], "labels": {0: "No limit"}},
    "daily_goal_xp": {"title": "🎯 Daily goal", "unit": "XP",
                      "help": "Earn this many points from your own steps each weekday to keep your 🔥 streak. "
                              "Approve = 10, submit = 30, answer a question = 5. Weekends never break it.",
                      "choices": [10, 30, 50, 100], "labels": {10: "10 XP (easy)", 30: "30 XP (steady)",
                                                               50: "50 XP (serious)", 100: "100 XP (intense)"}},
    "max_posted_age_hours": {"title": "🕐 Only recent jobs", "unit": "hours",
                             "help": "Ignore jobs posted longer ago than this. Fresh jobs get more replies.",
                             "choices": [24, 48, 72, 168, 0], "labels": {24: "1 day", 48: "2 days", 72: "3 days", 168: "1 week", 0: "Any age"}},
}


class SettingsError(ValueError):
    pass


def _doc():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    path = config.ensure_personal("rules")
    return y, path, y.load(path.read_text(encoding="utf-8"))


def get_settings() -> dict[str, Any]:
    _, _, doc = _doc()
    out = {}
    for key, path in SETTINGS.items():
        node = doc
        for p in path:
            node = node.get(p) if node is not None else None
        if node is None and key in TAILOR_DEFAULTS:
            node = TAILOR_DEFAULTS[key]
        out[key] = list(node) if isinstance(node, list) else node
    return out


NONE_OK = {"reject_if_german_required_at_least", "max_posted_age_hours", "per_company_per_30_days"}   # None = no filter


def _is_none(value: Any) -> bool:
    return value is None or str(value).strip().lower() in ("", "none", "0", "null", "no limit", "any")


def update_settings(changes: dict[str, Any]) -> dict[str, Any]:
    y, path, doc = _doc()
    for key, value in changes.items():
        if key not in SETTINGS:
            continue
        if key in NONE_OK and _is_none(value):
            value = None
        elif key in TAILOR_CHOICES:
            value = str(value).strip().lower()
            if value not in TAILOR_CHOICES[key]:
                raise SettingsError(f"{key} must be one of {list(TAILOR_CHOICES[key])}")
        elif key in ("german_level", "reject_if_german_required_at_least") and value not in LEVELS:
            raise SettingsError(f"{key} must be one of {LEVELS}")
        elif key in INT_KEYS:
            value = int(value)
            if value < (0 if key in ZERO_OK else 1):          # 0 for "Prepared in advance" = only when you click
                raise SettingsError(f"{key} must be at least {0 if key in ZERO_OK else 1}")
        elif key == "search_roles":
            from .master_select import FAMILIES, normalise_roles
            raw = [str(x).strip().lower() for x in (value if isinstance(value, list) else str(value).split(",")) if str(x).strip()]
            if not raw or any(x not in (*FAMILIES, "all") for x in raw):
                raise SettingsError(f"search_roles must be chosen from {list(FAMILIES)}")
            value = normalise_roles(raw)
        parent = doc
        for p in SETTINGS[key][:-1]:
            if p not in parent or parent[p] is None:
                parent[p] = {}
            parent = parent[p]
        parent[SETTINGS[key][-1]] = value
    if int(doc["scoring"]["tier_a_min"]) <= int(doc["scoring"]["tier_b_min"]):
        raise SettingsError("Tier A threshold must be above tier B.")
    with path.open("w", encoding="utf-8") as fh:
        y.dump(doc, fh)
    config.load.cache_clear()
    from . import filters
    filters._exclude_patterns.cache_clear()
    return get_settings()


def get_search_roles() -> list[str]:
    """Job areas selected in the user's last search (defaults to ['analyst'])."""
    from .master_select import normalise_roles
    try:
        raw = config.rules().get("caps", {}).get("search_roles")
    except Exception:
        raw = None
    return normalise_roles(raw) if raw else ["analyst"]


def save_search_roles(roles: list[str] | str) -> list[str]:
    """Persist the user's chosen job areas so scheduled runs reuse them."""
    from .master_select import normalise_roles
    cleaned = normalise_roles(roles)
    try:
        update_settings({"search_roles": cleaned})
    except Exception:
        pass
    return cleaned


# ---------------------------------------------------------------- answer bank fields (for the bot's editor)

ANSWER_FIELDS: list[tuple[str, str, str]] = [
    # (dotted key, label, kind: text | int | bool | choice:a,b,c)
    ("salary.expected_eur_gross_year", "💶 Expected salary (€/year)", "int"),
    ("earliest_start", "📅 Earliest start", "text"),
    ("notice_period", "⏳ Notice period", "text"),
    ("work_permit", "🛂 Work permit", "text"),
    ("needs_visa_sponsorship", "🛂 Visa sponsorship", "bool"),
    ("willing_to_relocate", "🚚 Relocation", "bool"),
    ("remote_preference", "🏠 Work mode", "choice:any,remote,hybrid,onsite"),
    ("city", "📍 City", "text"),
    ("phone", "📞 Phone", "text"),
    ("nationality", "🌍 Nationality", "text"),
    ("links.linkedin", "🔗 LinkedIn URL", "text"),
    ("links.github", "🔗 GitHub URL", "text"),
]


def _answers_path():
    from .profile_schema import ANSWER_BANK_PATH
    return ANSWER_BANK_PATH


def get_answers() -> dict[str, Any]:
    p = _answers_path()
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def answer_value(data: dict, dotted: str):
    node: Any = data
    for k in dotted.split("."):
        node = node.get(k) if isinstance(node, dict) else None
    return node


def set_answer(dotted: str, raw: Any) -> Any:
    """Validate and store one answer-bank value; returns the stored value."""
    from pydantic import ValidationError
    from .profile_schema import AnswerBank
    kind = next((k for key, _, k in ANSWER_FIELDS if key == dotted), "text")
    if kind == "int":
        digits = "".join(ch for ch in str(raw) if ch.isdigit())
        if not digits:
            raise SettingsError("Please send a number, e.g. 55000")
        value: Any = int(digits)
    elif kind == "bool":
        value = raw if isinstance(raw, bool) else str(raw).strip().lower() in ("yes", "ja", "true", "y", "1")
    elif kind.startswith("choice:"):
        options = kind.split(":", 1)[1].split(",")
        if raw not in options:
            raise SettingsError(f"Choose one of: {', '.join(options)}")
        value = raw
    else:
        value = str(raw).strip()
        if not value:
            raise SettingsError("Please send a value.")
    data = get_answers()
    node = data
    keys = dotted.split(".")
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value
    try:
        AnswerBank.model_validate(data)
    except ValidationError as exc:
        # allow saving while other fields are still TODO; only reject errors about this field
        if any(".".join(str(x) for x in e["loc"]) == dotted for e in exc.errors()):
            raise SettingsError(exc.errors()[0]["msg"])
    header = ("# Answers for application forms and packs. Local only (profile/ is gitignored).\n"
              "# phone / street_address / postal_code are used to fill forms only — never sent to an LLM.\n")
    _answers_path().write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return value


# Plain-words help and button texts for answer-bank fields (Yes/No get full sentences, not bare "Yes").
ANSWER_HELP: dict[str, dict] = {
    "needs_visa_sponsorship": {"help": "Forms often ask: “Do you require visa sponsorship to work in Germany?”",
                               "yes": "✅ Yes — I need a company to sponsor my visa", "no": "❌ No — I can already work in Germany"},
    "willing_to_relocate": {"help": "Forms often ask: “Are you willing to relocate to the job's city?”",
                            "yes": "✅ Yes — I would move for the job", "no": "❌ No — only jobs near me or remote"},
    "remote_preference": {"help": "What kind of work setup you prefer.",
                          "labels": {"any": "🔀 Any", "remote": "🏠 Remote", "hybrid": "🏢🏠 Hybrid", "onsite": "🏢 On-site"}},
    "salary.expected_eur_gross_year": {"help": "Your expected yearly salary before tax, in euros — used when forms ask “salary expectations”."},
    "earliest_start": {"help": "When you could start, e.g. “immediately” or a date like 2027-01-01."},
    "notice_period": {"help": "How long until you can leave your current job, e.g. “none” or “4 weeks”."},
    "work_permit": {"help": "Your right to work in Germany, in one line — e.g. “EU Blue Card” or “Residence permit, valid until 2028”."},
}
