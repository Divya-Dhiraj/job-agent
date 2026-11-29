"""Telegram switched off in the app: nothing is sent, and switching on again restores it."""
from jobagent import config
from jobagent.bot import notify


def test_off_means_silent(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(notify, "configured", lambda: True)
    sent = []
    monkeypatch.setattr(notify, "_call", lambda method, data=None, files=None: sent.append(method) or {"message_id": 1})
    notify.set_off(True)
    assert notify.is_off() and notify.send("hi") is None and not sent
    notify.set_off(False)
    assert not notify.is_off() and notify.send("hi") == {"message_id": 1} and sent == ["sendMessage"]
