"""Fill application forms directly in the phone's own browser with a bookmark ("Fill with Job Agent").

The bookmark runs on the form page, asks your Mac (through Tailscale) for your answers, fills the fields,
and shows a small panel: suggestion chips for empty required fields, CV/letter downloads, copy buttons for
this job's drafted answers. Nothing is submitted; file uploads are picked by you (browsers don't allow a script
to attach files). Sites that block the request get the answers through a small window from your Mac instead.

Security: only reachable inside your tailnet (the app's Tailscale-login check) plus a random token kept in
Keychain (`fill_token`) that is built into your bookmark. Passwords are never part of the answers.
"""
from __future__ import annotations

import json
import re
import secrets as pysecrets
from pathlib import Path
from urllib.parse import quote, urlparse

from sqlmodel import select

from . import db, secrets
from .models import Application, Job

STATIC = Path(__file__).parent / "ui" / "static"
OPEN = ("approved", "awaiting_approval", "submitted", "queued")


def token(create: bool = True) -> str | None:
    t = secrets.get("fill_token")
    if not t and create:
        t = pysecrets.token_urlsafe(18)
        secrets.put("fill_token", t)
    return t


def valid(t: str | None) -> bool:
    known = token(create=False)
    return bool(t and known and pysecrets.compare_digest(t, known))


def _key(u: str) -> tuple[str, str]:
    p = urlparse(u or "")
    return (p.hostname or "").lower().removeprefix("www."), p.path.rstrip("/")


# Bot traps ("honeypots"): fields only robots fill. Filling one gets the application flagged as spam.
TRAP_RX = re.compile(r"robots? only|for (?:bots|robots)|not (?:a |be )?(?:human|person)|if you(?:'| a)re (?:a )?human|"
                     r"leave (?:this|it)?\s*(?:field\s*)?(?:blank|empty)|keep (?:this )?(?:field )?(?:blank|empty)|"
                     r"honey ?pot|do not (?:fill|enter|change)|nicht ausfüllen|leer lassen|nur für (?:bots|roboter)", re.I)


def is_trap(label: str) -> bool:
    return bool(TRAP_RX.search(label or ""))


# Sites where many companies' jobs (and your own profile pages) share one host: same host ≠ same job.
JOB_BOARDS = ("indeed.", "linkedin.", "stepstone.", "xing.", "glassdoor.", "arbeitsagentur.", "monster.", "jobware.",
              "kununu.", "stellenanzeigen.", "meinestadt.")
SHARED_ATS = ("jobs.ashbyhq.com", "boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co",
              "apply.workable.com", "jobs.smartrecruiters.com", "join.com", "careers.smartrecruiters.com")


def is_job_board(host: str) -> bool:
    return any(b in host for b in JOB_BOARDS)


def _job_ids(u: str) -> set[str]:
    """Job ids in a URL: ?jk= / currentJobId= / jobId= … or a long number in the path (/jobs/view/4012345678)."""
    from urllib.parse import parse_qs
    p = urlparse(u or "")
    q = parse_qs(p.query)
    ids = {v[0] for k, v in q.items() if k.lower() in ("jk", "vjk", "currentjobid", "jobid", "job_id", "id", "refnr") and v and len(v[0]) >= 5}
    ids |= set(re.findall(r"\d{6,}", p.path))
    return ids


def same_page(a: str, b: str) -> bool:
    """The same job page — not just the same address: LinkedIn's search page (?currentJobId=…), Indeed (?jk=…) and
    other boards show many jobs at one address, so their job ids must match too."""
    if not a or not b or _key(a) != _key(b):
        return False
    ia, ib = _job_ids(a), _job_ids(b)
    if is_job_board(_key(a)[0]) or (ia and ib):
        return bool(ia & ib)
    return True


def same_job_site(page_url: str, job_url: str) -> int:
    """How well a page belongs to a job URL: 0 = not this job. Job boards need the same job id; shared ATS hosts
    the same company slug; a company's own careers site counts by host (longer common path = better)."""
    h1, p1 = _key(page_url)
    h2, p2 = _key(job_url)
    if not h1 or h1 != h2:
        return 0
    if is_job_board(h1):
        return 1000 if _job_ids(page_url) & _job_ids(job_url) else 0
    s1, s2 = p1.strip("/").split("/"), p2.strip("/").split("/")
    common = 0
    for a, b in zip(s1, s2):
        if a != b:
            break
        common += 1
    if h1 in SHARED_ATS and (common < 1 or not s1[0]):
        return 0                                   # another company on the same ATS
    return 10 + common


def match_app(page_url: str) -> int | None:
    """The application whose job/apply/form URL matches the page (see same_job_site)."""
    best, score = None, 0
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(OPEN))).all()
    for a, j in rows:
        urls = [j.apply_url, j.url, ((a.quality_report or {}).get("prefill") or {}).get("url")]
        for u in filter(None, urls):
            sc = same_job_site(page_url, u)
            if sc > score:
                best, score = a.id, sc
    return best


def apps_list() -> list[dict]:
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(("approved", "awaiting_approval")))).all()
    return [{"id": a.id, "title": j.title, "company": j.company_name} for a, j in rows][:30]


def pack(page_url: str, base: str, app_id: int | None = None) -> dict:
    from .apply import answers, form_prefill
    from .apply.dispatch import _person
    b = answers.bank()
    if b is None:
        return {"error": "your answer bank isn't set up yet"}
    try:
        person = _person()
    except Exception:
        person = {"first_name": "", "last_name": "", "email": "", "linkedin": None}
    fields = [[rx.pattern, v] for rx, v in form_prefill.field_values(b, person["first_name"], person["last_name"],
                                                                      person["email"], person.get("linkedin"))]
    saved = dict(b.custom or {})
    app_id = app_id or match_app(page_url)
    job, files, copy = None, {}, {}
    if app_id:
        with db.session() as s:
            a = s.get(Application, app_id)
            j = s.get(Job, a.job_id) if a else None
        if a and j:
            job = {"app_id": a.id, "title": j.title, "company": j.company_name}
            role = (a.quality_report or {}).get("form_answers") or {}
            saved.update(role)
            copy = {q: v for q, v in role.items() if len(v) > 80}
            t = token()
            if a.tailored_cv_path and Path(a.tailored_cv_path).exists():
                files["cv"] = f"{base}/api/fill/file?t={quote(t)}&app={a.id}&f=cv"
            if a.letter_path and Path(a.letter_path).exists():
                files["letter"] = f"{base}/api/fill/file?t={quote(t)}&app={a.id}&f=letter"
    return {"fields": fields, "saved": saved, "job": job, "files": files, "copy": copy, "apps": apps_list()}


def file_path(app_id: int, which: str) -> Path | None:
    with db.session() as s:
        a = s.get(Application, app_id)
    if not a:
        return None
    p = a.tailored_cv_path if which == "cv" else a.letter_path if which == "letter" else None
    return Path(p) if p and Path(p).exists() else None


def bookmarklet(base: str) -> str:
    src = (STATIC / "fill_bookmarklet.js").read_text(encoding="utf-8")
    src = src.replace("__BASE__", base).replace("__TOKEN__", token())
    # one line: strip comments/indentation (no string in the script contains "//" except URLs we keep)
    lines = []
    for line in src.splitlines():
        line = line.strip()
        if line.startswith("//"):
            continue
        lines.append(line)
    code = " ".join(lines)
    return "javascript:" + quote(code, safe="()[]{}=;:,.'!*+-/_$&|<>?@~^")


BRIDGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Job Agent</title><body style="font:16px -apple-system,Roboto,sans-serif;padding:24px">
<p>Loading your answers…</p><script>
fetch("/api/fill/pack" + location.search).then(r => r.json()).then(p => {
  if (window.opener) { window.opener.postMessage({jobagent: true, pack: p}, "*"); document.body.innerHTML = "<p>✅ Sent. Going back…</p>"; setTimeout(() => window.close(), 400); }
  else document.body.innerHTML = "<p>Open this from the form page's bookmark.</p>";
});
</script>"""


def engine_bookmarklet(base: str) -> str:
    """The phone bookmark: loads the same fill engine as the Chrome extension from your Job Agent (via Tailscale)."""
    code = ("(()=>{window.__JA={base:%s,token:%s};var s=document.createElement('script');"
            "s.src=%s+'/fill/engine.js?v='+Date.now();s.onerror=function(){alert('Job Agent: this site blocks helpers like this "
            "bookmark (its security settings), or Tailscale is off. For this form use 📱 Fill on phone in the Job Agent app - "
            "it fills and attaches your files there.')};"
            "document.documentElement.appendChild(s);})()") % (json.dumps(base), json.dumps(token()), json.dumps(base))
    return "javascript:" + quote(code, safe="()[]{}=;:,.'!*+-/_$&|<>?@~^")


def install_page(base: str) -> str:
    code = engine_bookmarklet(base)
    js = json.dumps(code)
    return f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Fill with Job Agent</title><style>body{{font:16px/1.5 -apple-system,Roboto,sans-serif;max-width:560px;margin:0 auto;padding:18px;color:#16181d}}
.btn{{display:block;width:100%;padding:14px;border-radius:12px;border:0;background:#2b5ce6;color:#fff;font-size:17px;font-weight:600;margin:12px 0}}
ol li{{margin-bottom:8px}} .m{{color:#5f6672;font-size:14px}} code{{background:#eef1f6;padding:1px 5px;border-radius:5px}}
a.bm{{display:inline-block;padding:8px 14px;border:1px dashed #2b5ce6;border-radius:10px;text-decoration:none}}</style></head><body>
<h2>📲 Fill with Job Agent</h2>
<p>Fill application forms right in your phone's browser — fast, no remote picture. Set it up once:</p>
<button class=btn id=cp>1. Copy the bookmark code</button>
<ol>
<li>Open this page in <b>Chrome</b>.</li>
<li>Tap <b>☆</b> (⋮ menu) to bookmark this page, then <b>Edit</b> the bookmark.</li>
<li>Name: <code>Fill</code>. URL: delete it and <b>paste</b> the copied code. Save.</li>
<li>On any application form: tap the address bar, type <code>Fill</code>, and tap the <b>Fill</b> bookmark (the one with the star).</li>
</ol>
<p class=m>It works like the Chrome extension: fills your details, picks dropdown options, <b>attaches your CV, cover letter and documents</b>,
remembers new answers, and on a job ad from anywhere it can <b>make a tailored CV + letter</b> in Resume Matcher. It never submits — that's you. On a computer you can also drag this to the bookmarks bar: <a class=bm href="{code.replace('"', '&quot;')}">Fill</a></p>
<p class=m>Needs Tailscale on (it talks only to your Mac). Some sites (e.g. Ashby) block all helpers with their security settings —
for those, use <b>📱 Fill on phone</b> in the Job Agent Android app: it fills and attaches your files there.</p>
<script>document.getElementById("cp").onclick = async () => {{ const c = {js};
  try {{ await navigator.clipboard.writeText(c); document.getElementById("cp").textContent = "✓ Copied — now bookmark this page and paste"; }}
  catch (e) {{ prompt("Copy this code:", c); }} }};</script></body></html>"""


# ---------------------------------------------------------------- native phone vault (Android Autofill + DocumentsProvider + in-app fill)

def _extra_field_pairs(b) -> list[list[str]]:
    """Additional personal facts from AnswerBank for native mobile autofill (passwords never included)."""
    if b is None:
        return []
    out: list[list[str]] = []
    if b.city:
        out.append([r"^country$|^land$|country of residence|wohnsitzland", "Germany"])
    if getattr(b, "nationality", None) and b.nationality != "TODO":
        out.append([r"nationality|staatsangehörig|citizenship", b.nationality])
    if getattr(b, "work_permit", None) and b.work_permit != "TODO":
        out.append([r"work.?permit|aufenthaltstitel|work.?auth|arbeitserlaubnis|residence.?permit", b.work_permit])
    if getattr(b, "needs_visa_sponsorship", None) is not None:
        out.append([r"sponsorship|sponsor.*visa|need.*visa|benötigen.*visum", "Yes" if b.needs_visa_sponsorship else "No"])
    anrede = next((v for k, v in (b.custom or {}).items() if re.match(r"\s*(anrede|salutation)\b", k, re.I) and v), None)
    if anrede:   # your saved "Anrede" also answers Salutation / Title / Ansprache (same as the extension)
        out.append([r"^(anrede|salutation|ansprache|form of address|title|titel|prefix)\b", anrede])
    if getattr(b, "willing_to_relocate", None) is not None:
        out.append([r"based in .*relocat|open to relocat",
                    "open to relocating" if b.willing_to_relocate else "not open to relocating"])
        out.append([r"relocat|umzug|umziehen|willing to move", "Yes" if b.willing_to_relocate else "No"])
    return out


def mobile_bundle() -> dict:
    """Complete private sync manifest for the phone's local vault: field rules, saved Q&A, active job packs & PDFs."""
    from . import documents
    from .apply import answers, form_prefill
    from .apply.dispatch import _person
    b = answers.bank()
    try:
        person = _person()
    except Exception:
        person = {"first_name": "", "last_name": "", "email": "", "linkedin": None}
    full_name = f"{person.get('first_name', '')} {person.get('last_name', '')}".strip()
    fields: list[list[str]] = []
    if full_name:
        # Must precede first.?name / last.?name so "Full name (enter first name and last name)" matches full name
        fields.append([r"\bfull.?name\b|^name$|ihr name|your name|vor-? und nachname", full_name])
    if b is not None:
        for rx, v in form_prefill.field_values(
                b, person["first_name"], person["last_name"], person["email"], person.get("linkedin")):
            if rx.pattern != r"^name$|full.?name|ihr name|your name":
                fields.append([rx.pattern, v])
        fields.extend(_extra_field_pairs(b))
    elif any(person.values()):
        for pat, val in [(r"first.?name|vorname|given", person.get("first_name", "")),
                         (r"last.?name|nachname|surname|family", person.get("last_name", "")),
                         (r"e-?mail", person.get("email", "")),
                         (r"linkedin", person.get("linkedin") or "")]:
            if val:
                fields.append([pat, val])
    saved = dict(b.custom or {}) if b is not None else {}

    lib_docs = []
    doc_mtimes: list[int] = []
    by_type: dict[str, list] = {}
    for d in documents.all_docs():
        try:
            st = d.path.stat()
        except OSError:
            continue
        mt = int(st.st_mtime)
        doc_mtimes.append(mt)
        by_type.setdefault(d.type, []).append((d, mt))
        lib_docs.append({
            "id": d.id, "type": d.type, "label": d.label, "filename": d.file,
            "size": st.st_size, "mtime": mt, "url": f"/api/mobile/doc/{quote(d.id)}",
        })

    # Pre-merged bundles when multiple reference letters or certificates exist (for single-file upload fields)
    for dtype, fname, title in (("reference", "All_Reference_Letters.pdf", "All Reference Letters (combined)"),
                                ("certificate", "All_Certificates.pdf", "All Certificates (combined)")):
        items = by_type.get(dtype) or []
        if len(items) > 1:
            grp_mt = max(mt for _, mt in items)
            lib_docs.insert(0, {
                "id": f"group_{dtype}", "type": f"{dtype}_bundle", "label": title, "filename": fname,
                "size": 0, "mtime": grp_mt, "url": f"/api/mobile/doc_group/{dtype}",
            })

    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(OPEN))
                      .order_by(Application.id.desc())).all()
    # Prioritize approved applications first so their PDFs sync to the phone before older submitted ones
    prio = {"approved": 0, "awaiting_approval": 1, "queued": 2, "submitted": 3}
    rows = sorted(rows, key=lambda pair: (prio.get(pair[0].status, 9), -pair[0].id))

    apps = []
    for a, j in rows[:40]:
        raw_url = j.apply_url or j.url or ""
        form_u = form_prefill.form_url(raw_url) if raw_url else ""
        pre_u = ((a.quality_report or {}).get("prefill") or {}).get("url") or ""
        urls = list(dict.fromkeys(u for u in (form_u, j.apply_url, j.url, pre_u) if u))
        role_answers = dict((a.quality_report or {}).get("form_answers") or {})
        files = []
        part_mtimes: list[int] = []
        cv_p = Path(a.tailored_cv_path) if a.tailored_cv_path else None
        lt_p = Path(a.letter_path) if a.letter_path else None
        if cv_p and cv_p.is_file():
            st = cv_p.stat()
            part_mtimes.append(int(st.st_mtime))
            files.append({"kind": "cv", "label": "📄 Tailored CV", "filename": cv_p.name,
                          "size": st.st_size, "mtime": int(st.st_mtime), "url": f"/api/mobile/file?app={a.id}&kind=cv"})
        if lt_p and lt_p.is_file():
            st = lt_p.stat()
            part_mtimes.append(int(st.st_mtime))
            files.append({"kind": "letter", "label": "✉️ Cover Letter", "filename": lt_p.name,
                          "size": st.st_size, "mtime": int(st.st_mtime), "url": f"/api/mobile/file?app={a.id}&kind=letter"})
        if cv_p and cv_p.is_file() and ((lt_p and lt_p.is_file()) or lib_docs):
            comb_name = cv_p.name.replace("_CV_", "_Bewerbungsunterlagen_") if "_CV_" in cv_p.name else f"{cv_p.stem}_Pack.pdf"
            comb_mt = max(part_mtimes + doc_mtimes) if (part_mtimes or doc_mtimes) else 0
            files.append({"kind": "combined", "label": "📎 Complete Pack (CV + Letter + Docs)", "filename": comb_name,
                          "size": 0, "mtime": comb_mt, "url": f"/api/mobile/file?app={a.id}&kind=combined"})
        apps.append({
            "app_id": a.id, "status": a.status, "title": j.title, "company": j.company_name,
            "form_url": form_u or raw_url, "urls": urls, "answers": role_answers, "files": files,
        })
    return {"fields": fields, "saved": saved, "apps": apps, "docs": lib_docs}


def mobile_doc_group(doc_type: str) -> Path | None:
    """Merge all library documents of `doc_type` (e.g. 'reference' or 'certificate') into one cached PDF."""
    from . import config, documents
    if doc_type not in ("reference", "certificate", "transcript"):
        return None
    parts = [d.path for d in documents.all_docs() if d.type == doc_type and d.path.is_file()]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    fname = {"reference": "All_Reference_Letters.pdf", "certificate": "All_Certificates.pdf"}.get(
        doc_type, f"All_{doc_type.title()}s.pdf")
    out = config.DATA_DIR / "uploads" / fname
    newest = max(int(p.stat().st_mtime) for p in parts)
    if not out.is_file() or int(out.stat().st_mtime) < newest:
        documents.combine(parts, out)
    return out


def mobile_file(app_id: int, kind: str) -> Path | None:
    """Return CV, cover letter, or on-demand combined PDF (CV + letter + library certificates) for `app_id`."""
    from . import documents
    if kind in ("cv", "letter"):
        return file_path(app_id, kind)
    if kind != "combined":
        return None
    with db.session() as s:
        a = s.get(Application, app_id)
    if not a or not a.tailored_cv_path:
        return None
    cv_p = Path(a.tailored_cv_path)
    if not cv_p.is_file():
        return None
    parts: list[Path] = [cv_p]
    if a.letter_path and Path(a.letter_path).is_file():
        parts.append(Path(a.letter_path))
    parts.extend(d.path for d in documents.all_docs() if d.path.is_file())
    if len(parts) == 1:
        return cv_p
    comb_name = cv_p.name.replace("_CV_", "_Bewerbungsunterlagen_") if "_CV_" in cv_p.name else f"{cv_p.stem}_Pack.pdf"
    out = cv_p.with_name(comb_name)
    newest = max(int(p.stat().st_mtime) for p in parts)
    if not out.is_file() or int(out.stat().st_mtime) < newest:
        documents.combine(parts, out)
    return out


def mobile_remember(items: list[dict]) -> int:
    """Save answers learned on the phone back to the answer bank / application form_answers (never passwords/consent)."""
    from .apply import answers, assist
    b = answers.bank()
    saved_n = 0
    for it in (items or [])[:100]:
        if not isinstance(it, dict):
            continue
        label = str(it.get("label") or "").strip()[:200]
        value = str(it.get("value") or "").strip()[:4000]
        kind = str(it.get("kind") or "text")
        app_id = it.get("app_id")
        if not label or not value:
            continue
        if re.search(r"password|passwort|kennwort|privacy|datenschutz|consent|einwillig|gdpr|dsgvo", label, re.I) or is_trap(label):
            continue
        assist.remember(label, value, kind, {"bank": b, "app_id": int(app_id) if app_id else None})
        saved_n += 1
    return saved_n
