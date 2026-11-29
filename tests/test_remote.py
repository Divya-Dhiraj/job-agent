"""Remote access via Tailscale Serve: only the user's own Tailscale login gets in."""
import json
import subprocess

import pytest

from jobagent import remote
from jobagent.ui import server

HOST = "macbook.tail1234.ts.net"
ME = "me@example.com"


@pytest.fixture
def remote_on(monkeypatch):
    monkeypatch.setattr(server, "_remote", lambda: {"enabled": True, "host": HOST, "login": ME})


def test_local_requests_unchanged(monkeypatch):
    monkeypatch.setattr(server, "_remote", lambda: {})
    assert server.check_request({"host": "127.0.0.1:8765"}, "GET") is None
    assert server.check_request({"host": "127.0.0.1:8765", "x-jobagent": "1"}, "POST") is None
    assert server.check_request({"host": "evil.example:8765"}, "GET") == "forbidden host"
    assert server.check_request({"host": "127.0.0.1:8765"}, "POST") == "forbidden"


def test_remote_off_refuses_tailscale_requests(monkeypatch):
    monkeypatch.setattr(server, "_remote", lambda: {})
    h = {"host": HOST, "tailscale-user-login": ME}
    assert server.check_request(h, "GET") == "remote access is off"
    # proxied with a localhost Host header but forwarded from elsewhere: still refused
    assert server.check_request({"host": "127.0.0.1:8765", "x-forwarded-for": "100.64.0.9"}, "GET") == "remote access is off"


def test_only_my_login_gets_in(remote_on):
    assert server.check_request({"host": HOST, "tailscale-user-login": ME}, "GET") is None
    assert server.check_request({"host": HOST, "tailscale-user-login": "ME@Example.com"}, "GET") is None
    assert server.check_request({"host": HOST, "tailscale-user-login": "friend@example.com"}, "GET") == "not your Tailscale account"
    assert server.check_request({"host": HOST}, "GET") == "not your Tailscale account"  # e.g. a shared/tagged device
    assert server.check_request({"host": "127.0.0.1:8765", "x-forwarded-for": "100.64.0.9"}, "GET") == "not your Tailscale account"


def test_remote_post_needs_header_and_same_origin(remote_on):
    base = {"host": HOST, "tailscale-user-login": ME}
    assert server.check_request({**base, "x-jobagent": "1", "origin": f"https://{HOST}"}, "POST") is None
    assert server.check_request({**base, "origin": f"https://{HOST}"}, "POST") == "forbidden"
    assert server.check_request({**base, "x-jobagent": "1", "origin": "https://evil.example"}, "POST") == "forbidden"


def test_setup_reads_tailscale_and_saves(monkeypatch, tmp_path):
    monkeypatch.setattr(remote, "REMOTE_PATH", tmp_path / "remote.yaml")
    monkeypatch.setattr(remote, "cli", lambda: "tailscale")
    calls = []
    st = {"BackendState": "Running", "Self": {"DNSName": HOST + ".", "UserID": 42},
          "User": {"42": {"LoginName": ME}}}

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(st), stderr="")
    monkeypatch.setattr(remote.subprocess, "run", fake_run)
    monkeypatch.setattr(remote, "_serve", lambda cmd: (calls.append(cmd), (0, ""))[1])
    data = remote.setup()
    assert data == {"enabled": True, "host": HOST, "login": ME, "port": 8765}
    assert ["tailscale", "serve", "--bg", "--https=443", "http://127.0.0.1:8765"] in calls
    assert remote.url() == f"https://{HOST}"
    remote.disable()
    assert remote.url() is None


def test_setup_explains_when_not_signed_in(monkeypatch):
    monkeypatch.setattr(remote, "cli", lambda: "tailscale")
    monkeypatch.setattr(remote.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, stdout=json.dumps({"BackendState": "NeedsLogin"}), stderr=""))
    with pytest.raises(remote.RemoteError, match="sign in"):
        remote.setup()


def test_app_buttons_only_when_configured(monkeypatch):
    from jobagent.bot import ui
    monkeypatch.setattr(remote, "url", lambda: None)
    assert ui.app_buttons() == []
    assert "remote setup" in ui.app_text()
    monkeypatch.setattr(remote, "url", lambda: f"https://{HOST}")
    row = ui.app_buttons()[0]
    assert row[0]["web_app"] == {"url": f"https://{HOST}"} and row[1]["url"] == f"https://{HOST}"


def test_ui_agent_is_defined():
    from jobagent import launchd
    p = launchd.plists()["com.jobagent.ui"]
    assert p["ProgramArguments"][1:] == ["ui", "--no-open"] and p["KeepAlive"] is True


def test_serve_returns_approval_link_instead_of_hanging():
    import sys
    script = "import time; print('Serve is not enabled on your tailnet.'); print('To enable, visit:'); " \
             "print('   https://login.tailscale.com/f/serve?node=abc', flush=True); time.sleep(60)"
    with pytest.raises(remote.RemoteError, match=r"login\.tailscale\.com/f/serve\?node=abc"):
        remote._serve([sys.executable, "-c", script], wait_s=10)
