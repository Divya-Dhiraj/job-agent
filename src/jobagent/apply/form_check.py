"""Check a pre-filled form before it's submitted: required fields empty (code) and answers that don't fit
their question (LLM). Fixes come from you (typed) or from the agent (role assistant)."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from ..llm.prompts import untrusted
from ..llm.router import run_task


class FieldIssue(BaseModel):
    field: str = Field(description="the field label exactly as given")
    problem: str = Field(description="short, plain explanation for the applicant")
    fix: Optional[str] = Field(default=None, description="a better value if you can tell from the candidate facts, else null")


class FormCheck(BaseModel):
    issues: list[FieldIssue] = Field(default_factory=list)


SYSTEM = ("You review a job application form the applicant is about to submit. For each field you get its label and "
          "the value that was filled in. Report ONLY real problems: a value that doesn't answer its question (e.g. a "
          "name in a motivation box, a phone number in a date field), an impossible or suspicious value (start date "
          "in the past, salary with the wrong unit), wrong language for the form, obvious typos in the candidate's own "
          "details. A start date on or after TODAY is fine. Do not report empty optional fields. "
          "Keep each problem short and friendly.")


def check(fields: list[dict], job_title: str, company: str, candidate_facts: str) -> list[dict]:
    """Return [{index, label, value, status: ok|missing|warn, problem, fix}] for every field."""
    import re
    from datetime import date
    from .form_prefill import CONSENT_RX
    rows = []
    for i, f in enumerate(fields, 1):
        label, value = f.get("label") or f"Field {i}", f.get("value") or ""
        if f.get("kind") == "checkbox" and CONSENT_RX.search(label):
            # consent boxes stay unticked until you confirm Submit — that's intended, not an error
            rows.append({"index": i, "label": label, "value": value or "ticked when you submit", "kind": "consent",
                         "required": bool(f.get("required")), "status": "ok", "problem": None, "fix": None})
            continue
        status = "missing" if f.get("required") and not str(value).strip() else "ok"
        rows.append({"index": i, "label": label, "value": value, "kind": f.get("kind"),
                     "required": bool(f.get("required")), "status": status,
                     "problem": "required but empty" if status == "missing" else None, "fix": None})
    filled = [r for r in rows if r["value"] and r["kind"] in ("text", "choice")]
    if filled:
        listing = "\n".join(f"- {r['label']}: {r['value']}" for r in filled)
        prompt = (f"TODAY: {date.today().isoformat()} (dates are often written DD/MM/YYYY in Germany)\n"
                  f"JOB: {job_title} at {company}\nCANDIDATE FACTS:\n{candidate_facts}\n\n"
                  f"FORM FIELDS (label: value) — labels come from the company's web page:\n{untrusted('form_fields', listing)}")
        try:
            out, _ = run_task("form_check", prompt, FormCheck, system=SYSTEM)
            by_label = {r["label"].strip().lower(): r for r in rows}
            for issue in out.issues:
                r = by_label.get(issue.field.strip().lower())
                if r and r["status"] == "ok":
                    r.update(status="warn", problem=issue.problem, fix=issue.fix)
        except Exception:
            pass  # the code check above still stands
    return rows


def summary(rows: list[dict]) -> tuple[int, int]:
    return sum(r["status"] == "missing" for r in rows), sum(r["status"] == "warn" for r in rows)
