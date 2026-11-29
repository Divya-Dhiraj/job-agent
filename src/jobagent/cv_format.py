"""📄 CV format: how Resume Matcher lays out the PDFs Job Agent makes (template, page, fonts, spacing, colour).

Resume Matcher's own dashboard remembers formatting only in that browser; its PDF endpoint takes the same options
as query parameters, so Job Agent stores your choice here (profile/cv_format.json) and passes it on every PDF.
Nothing in the Resume Matcher fork changes.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config

PATH = config.PROFILE_DIR / "cv_format.json"
TEMPLATES = {"swiss-single": "Swiss — one column (classic)", "swiss-two-column": "Swiss — two columns",
             "modern": "Modern (coloured headings)", "modern-two-column": "Modern — two columns",
             "clean": "Clean", "latex": "LaTeX (academic)", "vivid": "Vivid"}
FONTS = ["serif", "sans-serif", "inter", "roboto", "lato", "open-sans", "carlito", "liberation-serif", "caladea",
         "dejavu-serif", "mono", "fira-code", "liberation-mono"]
ACCENTS = ["blue", "green", "orange", "red"]
DEFAULT = {"template": "swiss-single", "pageSize": "A4", "marginTop": 10, "marginBottom": 10, "marginLeft": 10,
           "marginRight": 10, "sectionSpacing": 3, "itemSpacing": 2, "lineHeight": 3, "fontSize": 3, "headerScale": 3,
           "headerFont": "serif", "bodyFont": "sans-serif", "compactMode": False, "showContactIcons": False,
           "accentColor": "blue"}


def clean(raw: dict | None) -> dict:
    """Only known keys with allowed values (anything else falls back to the default)."""
    out = dict(DEFAULT)
    for k, v in (raw or {}).items():
        if k not in DEFAULT:
            continue
        if k == "template" and v in TEMPLATES or k == "pageSize" and v in ("A4", "LETTER") \
                or k in ("headerFont", "bodyFont") and v in FONTS or k == "accentColor" and v in ACCENTS:
            out[k] = v
        elif k in ("compactMode", "showContactIcons"):
            out[k] = bool(v) and str(v).lower() not in ("0", "false", "no")
        elif k.startswith("margin"):
            try:
                out[k] = min(25, max(5, int(v)))
            except (TypeError, ValueError):
                pass
        elif k in ("sectionSpacing", "itemSpacing", "lineHeight", "fontSize", "headerScale"):
            try:
                out[k] = min(5, max(1, int(v)))
            except (TypeError, ValueError):
                pass
    return out


def from_rm(s: dict) -> dict:
    """Resume Matcher's nested format (its Formatting panel) → our flat PDF parameters."""
    m, sp, fs = s.get("margins") or {}, s.get("spacing") or {}, s.get("fontSize") or {}
    return clean({"template": s.get("template"), "pageSize": s.get("pageSize"),
                  "marginTop": m.get("top"), "marginBottom": m.get("bottom"), "marginLeft": m.get("left"), "marginRight": m.get("right"),
                  "sectionSpacing": sp.get("section"), "itemSpacing": sp.get("item"), "lineHeight": sp.get("lineHeight"),
                  "fontSize": fs.get("base"), "headerScale": fs.get("headerScale"), "headerFont": fs.get("headerFont"),
                  "bodyFont": fs.get("bodyFont"), "compactMode": s.get("compactMode"),
                  "showContactIcons": s.get("showContactIcons"), "accentColor": s.get("accentColor")})


def to_rm(f: dict) -> dict:
    f = clean(f)
    return {"template": f["template"], "pageSize": f["pageSize"],
            "margins": {"top": f["marginTop"], "bottom": f["marginBottom"], "left": f["marginLeft"], "right": f["marginRight"]},
            "spacing": {"section": f["sectionSpacing"], "item": f["itemSpacing"], "lineHeight": f["lineHeight"]},
            "fontSize": {"base": f["fontSize"], "headerScale": f["headerScale"], "headerFont": f["headerFont"], "bodyFont": f["bodyFont"]},
            "compactMode": f["compactMode"], "showContactIcons": f["showContactIcons"], "accentColor": f["accentColor"]}


def _rm_http():
    import httpx
    return httpx.Client(base_url=config.load("resume_matcher")["base_url"], timeout=3)


def load() -> dict:
    """One format for both apps: what you last saved in Resume Matcher's Formatting panel or in Job Agent's Settings
    (both write to Resume Matcher's server); the local copy is used when Resume Matcher isn't reachable."""
    try:
        with _rm_http() as h:
            s = h.get("/api/v1/config/template-settings").json().get("settings")
        if isinstance(s, dict) and s.get("template"):
            fmt = from_rm(s)
            try:
                PATH.parent.mkdir(parents=True, exist_ok=True)
                PATH.write_text(json.dumps(fmt, indent=2), encoding="utf-8")
            except OSError:
                pass
            return fmt
    except Exception:
        pass
    try:
        return clean(json.loads(PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULT)


def save(raw: dict) -> dict:
    """Saved here and in Resume Matcher, so its dashboard (Mac and phone) shows the same format."""
    fmt = clean(raw)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(fmt, indent=2), encoding="utf-8")
    try:
        with _rm_http() as h:
            h.put("/api/v1/config/template-settings", json={"settings": to_rm(fmt)}).raise_for_status()
    except Exception:
        pass                                       # Resume Matcher down: it picks the format up next time you save
    return fmt


def params(fmt: dict | None = None) -> dict:
    """Query parameters for Resume Matcher's /resumes/{id}/pdf."""
    f = clean(fmt) if fmt is not None else load()
    return {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in f.items()}


def preview(fmt: dict, family: str = "analyst") -> bytes:
    """Your base CV rendered with these settings (for the live preview)."""
    from .resume_matcher import ResumeMatcher, settings
    rid = settings()["masters"][family]["resume_id"]
    return ResumeMatcher().cv_pdf(rid, fmt)


def apply_to_waiting() -> int:
    """Re-make the PDFs of applications still in Review with the current format (same content, new layout)."""
    from sqlmodel import select
    from . import db
    from .models import Application
    from .resume_matcher import ResumeMatcher
    rm, n = ResumeMatcher(), 0
    with db.session() as s:
        apps = s.exec(select(Application).where(Application.status.in_(("awaiting_approval", "qa_failed", "approved")))).all()
    for a in apps:
        rid = (a.quality_report or {}).get("rm_resume_id")
        if not rid or not a.tailored_cv_path:
            continue
        try:
            Path(a.tailored_cv_path).write_bytes(rm.cv_pdf(rid))
            if a.letter_path and (letter := rm.letter_pdf(rid)):
                Path(a.letter_path).write_bytes(letter)
            n += 1
        except Exception:
            continue
    return n


_PREVIEWS: "dict[tuple, list[str]]" = {}   # (family, CV content, format) → page images; going back to a format is instant
_MAX_PREVIEWS = 40


def _content_key(family: str) -> str:
    """Changes when your base CV's text changes in Resume Matcher (so a cached preview is never stale)."""
    import hashlib
    from .resume_matcher import ResumeMatcher, settings
    rec = ResumeMatcher().get_resume(settings()["masters"][family]["resume_id"])
    return hashlib.sha256(json.dumps(rec.get("processed_resume"), sort_keys=True, default=str).encode()).hexdigest()[:16]


def preview_pages(fmt: dict, family: str = "analyst", dpi: int = 80) -> list[str]:
    """The preview as PNG images (base64), one per page — shows in every browser and in the phone app.
    No AI involved: Resume Matcher only lays the same CV out again. Cached per CV text + format."""
    key = (family, _content_key(family), tuple(sorted(params(fmt).items())), dpi)
    if key in _PREVIEWS:
        _PREVIEWS[key] = _PREVIEWS.pop(key)        # most recently used last
        return _PREVIEWS[key]
    pages = _render_pages(fmt, family, dpi)
    _PREVIEWS[key] = pages
    while len(_PREVIEWS) > _MAX_PREVIEWS:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    return pages


def _render_pages(fmt: dict, family: str, dpi: int) -> list[str]:
    import base64
    import shutil
    import subprocess
    import tempfile
    pdf = preview(fmt, family)
    tool = shutil.which("pdftoppm") or "/opt/homebrew/bin/pdftoppm"
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "cv.pdf"
        src.write_bytes(pdf)
        subprocess.run([tool, "-png", "-r", str(dpi), "-l", "3", str(src), str(Path(d) / "p")], check=True,
                       capture_output=True, timeout=60)
        return [base64.b64encode(p.read_bytes()).decode() for p in sorted(Path(d).glob("p*.png"))]
