"""Stage 5 quality gate: LLM F (Gemini, different family from the writer) + code checks."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from .llm.prompts import untrusted
from .llm.router import run_task

MIN_COVERAGE = 0.70
MAX_PAGES = 2
BLOCK_ON_CONTENT = False   # user: don't judge Resume Matcher's content; notes only


class QualityOut(BaseModel):
    fabricated_claims: list[str] = Field(default_factory=list,
        description="NEW facts not in the base CV: skills/tools/methods, employers, job titles, dates, degrees, certifications, language levels, changed or invented numbers, responsibilities the CV never mentions")
    embellishments: list[str] = Field(default_factory=list,
        description="True facts reworded in vaguer, inflated or buzzword-heavy ways (no new fact added)")
    tone_issues: list[str] = Field(default_factory=list)
    wrong_company_or_role: bool = False
    notes: str = ""


GATE_SYSTEM = (
    "You audit a tailored CV and cover letter against the candidate's ORIGINAL base CV. The base CV may contain "
    "several versions of the same person's CV (marked 'OTHER TRUE FACTS'); a fact found in ANY version is true.\n"
    "fabricated_claims = NEW facts the base CV does not support: skills, tools or methods it never mentions, "
    "employers, job titles, dates, degrees, certifications, language levels, numbers that are changed or invented, "
    "team sizes, responsibilities or achievements the CV never states. Quote each claim.\n"
    "embellishments = true facts reworded vaguely or with inflated/buzzword language, without adding a new fact.\n"
    "NEVER flag: the candidate's name, contact details or address block, the letter date, the recipient/company "
    "address, the salutation; facts about the employer or the role taken from the job ad (company mission, "
    "programme names, start dates the company offers); generic motivation sentences; reordering or shortening "
    "true facts. The base CV text deliberately omits contact details.\n"
    "Also list unprofessional or exaggerated tone, and whether the letter names the wrong company or role."
)


@dataclass
class GateResult:
    passed: bool
    hard_fail: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    coverage: float | None = None
    achievable_coverage: float | None = None
    model: str | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()

    def feedback(self) -> str:
        return "; ".join(self.hard_fail + self.warnings)


STOP = set("and or the a an of in for with to on at by from as is are be using use experience knowledge strong "
           "good solid excellent hands skills skill ability years year degree related field equivalent practical "
           "understanding working proficiency proficient fluent fluency including e.g eg etc like".split())


def _key_terms(term: str) -> list[str]:
    words = re.findall(r"[a-z0-9+#./-]+", term.lower())
    return [w.strip(".-/") for w in words if w.strip(".-/") and w not in STOP and (len(w) > 2 or w in ("r", "c", "go", "bi", "ml", "ai"))]


def _has(text: str, term: str) -> bool:
    """A requirement counts as covered when most of its key words appear (requirements are often sentences)."""
    t, k = text.lower(), term.lower().strip()
    if not k:
        return True
    if k in t:
        return True
    keys = _key_terms(k)
    if not keys:
        return fuzz.partial_ratio(k, t) >= 90
    hits = sum(1 for w in keys if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t))
    return hits / len(keys) >= 0.5


def keyword_coverage(must_have: list[str], tailored: str, base: str) -> tuple[float | None, float | None]:
    if not must_have:
        return None, None
    covered = [k for k in must_have if _has(tailored, k)]
    achievable = [k for k in must_have if _has(base, k)]
    cov = len(covered) / len(must_have)
    ach = (len([k for k in achievable if _has(tailored, k)]) / len(achievable)) if achievable else None
    return cov, ach


def pdf_pages(data: bytes | None) -> int:
    if not data or not data.startswith(b"%PDF"):
        return 0
    return len(re.findall(rb"/Type\s*/Page(?!s)", data))


LETTER_PARTS = {
    "de": [r"\bbewerbung\b|\bbetreff\b", r"sehr geehrte|hallo|guten tag", r"mit freundlichen grüßen|beste grüße|viele grüße"],
    "en": [r"application|re:|subject", r"dear|hello", r"sincerely|kind regards|best regards|regards"],
}


_COMMON = set("""a an and or the of in on at to for with by from as is are be was were this that these those it its our your
their my we you they he she i me us them new using use used via per into over under across through within without about
summary experience education skills projects languages certifications profile work professional technical key core
january february march april may june july august september october november december present current
germany munich berlin hamburg india european english german french""".split())


MAX_BULLET_WORDS = 23   # Resume Matcher's rule: 18–23 words
WEAK_OPENING = re.compile(r"^\s*(responsible for|tasked with|in charge of|assisted (with|in)|helped( with)?|worked on|involved in|"
                          r"participated in|duties included|verantwortlich für|zuständig für|mitarbeit (bei|an|in)|"
                          r"unterstützung (bei|von)|beteiligt an|mitwirkung (bei|an))\b", re.I)


def _bullets(cv: dict) -> list[str]:
    """Every bullet in a Resume Matcher CV (work, projects, custom sections)."""
    out: list[str] = []
    for sec in ("workExperience", "personalProjects"):
        for item in (cv.get(sec) or []):
            out += [b for b in (item.get("description") or []) if isinstance(b, str)]
    for sec in (cv.get("customSections") or {}).values():
        for item in (sec.get("items") or []) if isinstance(sec, dict) else []:
            out += [b for b in (item.get("description") or []) if isinstance(b, str)]
    return [b.strip() for b in out if b and b.strip()]


def style_notes(cv: dict) -> list[str]:
    """Local, no-AI style checks from the EU CV evidence: bullets under 20 words, no weak openings.
    Notes start with "style:" so the card shows them under ⚠️ things to check."""
    bullets = _bullets(cv or {})
    long_ = [b for b in bullets if len(b.split()) > MAX_BULLET_WORDS]
    weak = [b for b in bullets if WEAK_OPENING.match(b)]
    short = lambda b: " ".join(b.split()[:6]) + "…"
    notes = []
    if long_:
        notes.append(f"style: {len(long_)} bullet{'s' if len(long_) > 1 else ''} over {MAX_BULLET_WORDS} words — "
                     + "; ".join(f"“{short(b)}” ({len(b.split())} words)" for b in long_[:3]))
    if weak:
        notes.append("style: weak opening — " + "; ".join(f"“{short(b)}”" for b in weak[:3])
                     + " (start with an action word or the subject, e.g. “Built…”, “Konzernabschluss…”)")
    from collections import Counter
    firsts = Counter(re.sub(r"[^\wäöüß-]", "", b.split()[0]).capitalize() for b in bullets if b.split())
    repeated = [(w, n) for w, n in firsts.most_common() if n > MAX_SAME_VERB and len(w) > 1]
    if repeated:
        notes.append("style: same opening word too often — " + ", ".join(f"“{w}” {n}×" for w, n in repeated[:3])
                     + f" (use each at most {MAX_SAME_VERB}×; vary with plain verbs like Built, Designed, Wrote, Automated)")
    posh = sorted({m.group(0).capitalize() for b in bullets for m in POSH_VERBS.finditer(b)})
    if posh:
        notes.append("style: inflated words — " + ", ".join(f"“{w}”" for w in posh[:5]) + " (use plain verbs instead)")
    return notes


MAX_SAME_VERB = 2
POSH_VERBS = re.compile(r"\b(spearhead\w*|orchestrat\w*|leverag\w*|champion\w*|pioneer\w*|revolutioni[sz]\w*|architected|"
                        r"catalyz\w*|envision\w*|harness\w*|honed|foster\w*|synergi[sz]\w*|utili[sz]\w*|facilitat\w*)\b", re.I)


_DE_WORDS = re.compile(r"\b(und|der|die|das|für|mit|von|bei|zur|zum|durch|sowie)\b", re.I)
_PLAIN_NOUN = re.compile(r"^[A-ZÄÖÜ][a-zäöüß]+(-[A-ZÄÖÜa-zäöüß][a-zäöüß]+)*$")
# ordinary German noun shapes; tool names (Python, Docker, Snowflake, Kafka) rarely look like this
_GERMAN_NOUN = re.compile(r"[äöüß]|(e|en|ern|ung|ungen|heit|keit|schaft|nis|nisse|tät|ik|ion|ionen|ismus)$")


def looks_german(text: str) -> bool:
    words = len(text.split()) or 1
    return len(_DE_WORDS.findall(text)) / words > 0.04


def new_terms(base_cv_text: str, tailored_cv_text: str, limit: int = 12, language: str | None = None) -> list[str]:
    """Local, no-AI safety net: tools / names / acronyms in the tailored CV that appear nowhere in your base CVs.
    Catches invented skills even when the AI fact-check can't run.
    German CVs capitalise every noun, and the base CVs are English, so there only tool-shaped words
    (acronyms, digits, mixed case like PowerBI / Node.js) count — not ordinary nouns like 'Datenanalyse'."""
    german = language == "de" if language else looks_german(tailored_cv_text)
    base = base_cv_text.lower()
    base_words = set(re.findall(r"[a-z0-9+#]+", base))
    found: list[str] = []
    for m in re.finditer(r"\b([A-Z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]|[A-Z]{2,}[0-9]*)\b", tailored_cv_text):
        term = m.group(1)
        before = tailored_cv_text[max(0, m.start() - 4):m.start()]
        line_start = tailored_cv_text.rfind("\n", 0, m.start()) + 1
        if not tailored_cv_text[line_start:m.start()].strip(" -•*·\t:") or re.search(r"[.!?:]\s*$", before):
            continue   # first word of a line / bullet / sentence ("Formulated …"): ordinary capitalisation
        if german and _PLAIN_NOUN.match(term) and (_GERMAN_NOUN.search(term) or len(term) >= 12):
            continue
        low = term.lower().strip(".-")
        if len(low) < 2 or low in _COMMON or low in base or low in found or (low.endswith("s") and low[:-1] in base):
            continue
        parts = re.findall(r"[a-z0-9+#]+", low)
        if parts and all(p in base_words for p in parts):
            continue
        found.append(low)
        if len(found) >= limit:
            break
    return found


def check(*, base_cv_text: str, tailored_cv_text: str, letter_text: str, company: str, role: str,
          must_have: list[str], contact_person: str | None, language: str, cv_pdf: bytes | None,
          letter_pdf: bytes | None) -> GateResult:
    res = GateResult(passed=True)
    # --- code checks
    pages = pdf_pages(cv_pdf)
    if pages == 0:
        res.hard_fail.append("CV PDF did not render")
    elif pages > MAX_PAGES:
        res.warnings.append(f"CV is {pages} pages (aim for {MAX_PAGES})")
    if not letter_text.strip():
        res.hard_fail.append("no cover letter generated")
    elif pdf_pages(letter_pdf) == 0:
        res.hard_fail.append("cover letter PDF did not render")
    first_word = re.sub(r"[^\w]", " ", company).split()[0] if company.strip() else ""
    if letter_text and first_word and first_word.lower() not in letter_text.lower():
        res.hard_fail.append(f"cover letter does not mention {company}")
    if contact_person and letter_text:
        surname = contact_person.split()[-1]
        if surname.lower() not in letter_text.lower():
            res.warnings.append(f"letter is not addressed to {contact_person}")
    missing_parts = [p for p in LETTER_PARTS.get(language, LETTER_PARTS["en"]) if not re.search(p, letter_text, re.I)]
    if letter_text and missing_parts:
        res.warnings.append("letter layout: missing subject/salutation/closing (DIN 5008)")
    res.coverage, res.achievable_coverage = keyword_coverage(must_have, tailored_cv_text + "\n" + letter_text, base_cv_text)
    if res.achievable_coverage is not None and res.achievable_coverage < MIN_COVERAGE:
        (res.hard_fail if BLOCK_ON_CONTENT else res.warnings).append(f"must-have keyword coverage {res.achievable_coverage:.0%} of what the base CV supports (<70%)")
    elif res.coverage is not None and res.coverage < MIN_COVERAGE:
        res.warnings.append(f"only {res.coverage:.0%} of must-haves covered — the base CV lacks some of them")

    # --- local safety net (always runs, even when the AI review below can't)
    local_new = new_terms(base_cv_text, tailored_cv_text, language=language)
    if local_new:
        res.warnings.append("not in your CV: " + ", ".join(local_new))

    # --- LLM F: fabrication + tone
    prompt = (f"TARGET: {role} at {company}\n\nBASE CV (the only source of truth):\n{base_cv_text}\n\n"
              f"TAILORED CV:\n{tailored_cv_text}\n\nCOVER LETTER:\n{letter_text}")
    try:
        out, model = run_task("quality_gate", prompt, QualityOut, system=GATE_SYSTEM)
    except Exception as exc:  # the content review is advisory; never block on it
        res.warnings.append("⚠️ AI fact-check couldn't run (" + str(exc)[:80] + ") — read the CV yourself before sending")
        res.passed = not res.hard_fail
        return res
    res.model = model
    # User decision (2026-11-23): Resume Matcher's wording is the user's responsibility.
    # Content findings are shown as notes on the card; only technical problems block.
    if BLOCK_ON_CONTENT and out.fabricated_claims:
        res.hard_fail += [f"fabricated: {c}" for c in out.fabricated_claims]
    else:
        res.warnings += [f"not in your CV: {c}" for c in out.fabricated_claims[:8]]
    if out.wrong_company_or_role:
        res.hard_fail.append("letter names the wrong company or role")
    res.warnings += [f"wording: {t}" for t in out.embellishments[:5]]
    res.warnings += [f"tone: {t}" for t in out.tone_issues[:3]]
    res.passed = not res.hard_fail
    return res
