"""Send an approved application by email via Gmail (letter text as body, PDFs attached)."""
from __future__ import annotations

from pathlib import Path

from ..tracking import gmail_client


def subject_for(title: str, language: str) -> str:
    return f"Bewerbung als {title}" if language == "de" else f"Application: {title}"


def send_application(to: str, title: str, language: str, body: str, cv: str, letter_pdf: str | None,
                     subject: str | None = None) -> dict:
    """body = the short application email (✉️ on the Review card); the CV and cover letter go as attachments."""
    files = [p for p in (cv, letter_pdf) if p and Path(p).exists()]
    sent = gmail_client.send(to, subject or subject_for(title, language), body, files)
    try:
        gmail_client.add_label(sent["id"], "Jobs/Applied")
    except Exception:
        pass
    return sent
