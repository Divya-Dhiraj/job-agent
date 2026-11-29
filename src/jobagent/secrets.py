"""Secrets in the system keychain via `keyring` (macOS Keychain, Windows Credential Manager, Linux Secret Service).
Never log or print values."""
from __future__ import annotations

import keyring

SERVICE = "jobagent"
KNOWN = ("gemini_api_key", "telegram_bot_token", "telegram_chat_id", "google_oauth_token", "google_oauth_client",
         "preferred_password", "fill_token")   # preferred_password: usual job-site password; fill_token: phone bookmark


class MissingSecret(RuntimeError):
    pass


SANDBOX_ALLOWED = {"fill_token"}   # in a sandbox (tests / UI checks) nothing real can be sent or reached
# a person's own accounts: each profile has its own (Gmail, Telegram, usual job-site password). The first profile
# keeps the original names; others are stored as "<name>@<profile id>". Gemini key / pairing codes stay shared.
PERSONAL = {"telegram_bot_token", "telegram_chat_id", "google_oauth_token", "google_oauth_client", "preferred_password"}


def key(name: str) -> str:
    from . import config
    return name if name not in PERSONAL or config.IS_ORIGINAL else f"{name}@{config.PROFILE_ID}"


def get(name: str) -> str | None:
    import os
    if os.environ.get("JOBAGENT_SANDBOX") and name not in SANDBOX_ALLOWED:
        return None
    return keyring.get_password(SERVICE, key(name))


def require(name: str) -> str:
    value = get(name)
    if not value:
        raise MissingSecret(
            f"Keychain item '{name}' is missing. Set it with:  uv run jobagent secret set {name}"
        )
    return value


def put(name: str, value: str) -> None:
    keyring.set_password(SERVICE, key(name), value)


def delete(name: str) -> None:
    keyring.delete_password(SERVICE, key(name))
