"""A site that says 'too many requests' is waited for (Retry-After) and slowed down, not given up on."""
import asyncio

import httpx

from jobagent.sources import http as polite


def test_429_waits_and_slows_down(monkeypatch):
    calls, waits = [], []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "7"})
        return httpx.Response(200, json={"ok": True})

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(polite.asyncio, "sleep", fake_sleep)

    async def go():
        async with polite.PoliteClient(per_host_delay=0, transport=httpx.MockTransport(handler), check_robots=False) as c:
            r = await c.get("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/jobs")
            return r, c._slow.get(c._pace_key("other.wd3.myworkdayjobs.com"), 0)
    r, delay = asyncio.run(go())
    assert r.status_code == 200 and len(calls) == 3 and 7.0 in waits
    assert delay >= 2                                               # all Workday tenants are paced slower now
