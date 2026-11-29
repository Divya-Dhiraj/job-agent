"""Gmail (+ optional Calendar) via OAuth desktop flow. Client config and token live in Keychain."""
from __future__ import annotations

import base64
import json
import mimetypes
from email.message import EmailMessage
from functools import lru_cache
from pathlib import Path

from .. import secrets

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",     # read + label replies, read alert emails
    "https://www.googleapis.com/auth/gmail.send",       # send approved applications / follow-ups
    "https://www.googleapis.com/auth/calendar.events",  # optional interview events
]


def authorize(client_secret_file: str) -> str:
    """One-time: run the browser consent flow and store client + token in Keychain."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    client_cfg = json.loads(Path(client_secret_file).read_text())
    flow = InstalledAppFlow.from_client_config(client_cfg, SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    secrets.put("google_oauth_client", json.dumps(client_cfg))
    secrets.put("google_oauth_token", creds.to_json())
    return creds.id_token.get("email") if getattr(creds, "id_token", None) else "authorized"


def _creds():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    raw = secrets.require("google_oauth_token")
    creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        secrets.put("google_oauth_token", creds.to_json())
    return creds


def configured() -> bool:
    return bool(secrets.get("google_oauth_token"))


@lru_cache
def gmail():
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=_creds(), cache_discovery=False)


@lru_cache
def calendar():
    from googleapiclient.discovery import build
    return build("calendar", "v3", credentials=_creds(), cache_discovery=False)


def my_address() -> str:
    return gmail().users().getProfile(userId="me").execute()["emailAddress"]


def send(to: str, subject: str, body: str, attachments: list[str] | None = None,
         thread_id: str | None = None, in_reply_to: str | None = None) -> dict:
    msg = EmailMessage()
    msg["To"], msg["From"], msg["Subject"] = to, my_address(), subject
    if in_reply_to:
        msg["In-Reply-To"] = msg["References"] = in_reply_to
    msg.set_content(body)
    for path in attachments or []:
        p = Path(path)
        ctype, _ = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    payload = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
    return gmail().users().messages().send(userId="me", body=payload).execute()


def label_id(name: str) -> str:
    svc = gmail().users().labels()
    for lab in svc.list(userId="me").execute().get("labels", []):
        if lab["name"] == name:
            return lab["id"]
    return svc.create(userId="me", body={"name": name, "labelListVisibility": "labelShow",
                                         "messageListVisibility": "show"}).execute()["id"]


def add_label(message_id: str, name: str) -> None:
    gmail().users().messages().modify(userId="me", id=message_id, body={"addLabelIds": [label_id(name)]}).execute()


def search(query: str, max_results: int = 50) -> list[dict]:
    res = gmail().users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    return res.get("messages", [])


def get_message(message_id: str) -> dict:
    return gmail().users().messages().get(userId="me", id=message_id, format="full").execute()


def header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def body_text(msg: dict) -> tuple[str, str]:
    """(plain text, html) of a message."""
    plain, html = [], []

    def walk(part):
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data:
            text = base64.urlsafe_b64decode(data + "==").decode("utf-8", "replace")
            (plain if mime == "text/plain" else html if mime == "text/html" else plain).append(text)
        for p in part.get("parts", []) or []:
            walk(p)
    walk(msg.get("payload", {}))
    return "\n".join(plain), "\n".join(html)


def create_event(summary: str, start_iso: str, end_iso: str, description: str = "") -> dict:
    return calendar().events().insert(calendarId="primary", body={
        "summary": summary, "description": description,
        "start": {"dateTime": start_iso, "timeZone": "Europe/Berlin"},
        "end": {"dateTime": end_iso, "timeZone": "Europe/Berlin"},
    }).execute()
