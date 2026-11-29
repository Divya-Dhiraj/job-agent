"""Polite async HTTP: global concurrency cap, per-host delay, robots.txt for HTML pages, retries."""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from .. import config

USER_AGENT = "jobagent-personal/0.1 (personal job search, low volume)"
# Hosts that rate-limit hard get a longer gap between requests (seconds).
SLOW_HOSTS = {"myworkdayjobs.com": 6.0, "arbeitsagentur.de": 1.0}


MAX_ATTEMPTS = 3        # network errors / server errors
MAX_ATTEMPTS_429 = 5    # "too many requests"
MAX_HOST_DELAY = 30.0   # seconds between requests to a site that keeps saying "too many requests"


def _retry_after(resp: httpx.Response, default: float) -> float:
    """Seconds the site asks us to wait (Retry-After), capped at 2 minutes."""
    try:
        return min(120.0, max(1.0, float(resp.headers.get("retry-after", default))))
    except ValueError:
        return default


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 500, 502, 503, 504)
    return isinstance(exc, (httpx.TransportError,))


class RobotsDisallowed(RuntimeError):
    pass


class PoliteClient:
    def __init__(self, concurrency: int | None = None, per_host_delay: float | None = None,
                 timeout: float = 25.0, transport: httpx.AsyncBaseTransport | None = None,
                 check_robots: bool = True):
        crawl = config.rules().get("crawl", {})
        self.sem = asyncio.Semaphore(concurrency or crawl.get("concurrency", 10))
        self.delay = per_host_delay if per_host_delay is not None else crawl.get("per_host_delay_s", 2.0)
        self.http = httpx.AsyncClient(timeout=timeout, follow_redirects=True, transport=transport,
                                      headers={"User-Agent": USER_AGENT, "Accept-Language": "en,de;q=0.8"})
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._slow: dict[str, float] = {}          # sites that answered 429 get a longer gap for this run
        self._robots: dict[str, RobotFileParser | None] = {}
        self.check_robots = check_robots

    async def __aenter__(self) -> "PoliteClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()

    def _delay_for(self, host: str) -> float:
        if self.delay <= 0:  # delays explicitly disabled (tests)
            return 0.0
        return max([self.delay, self._slow.get(self._pace_key(host), 0.0)]
                   + [d for suffix, d in SLOW_HOSTS.items() if host.endswith(suffix)])

    @staticmethod
    def _pace_key(host: str) -> str:
        """Workday tenants share one platform that rate-limits per client: pace them as one host."""
        return next((suffix for suffix in SLOW_HOSTS if host.endswith(suffix)), host)

    async def _wait_host(self, host: str) -> None:
        host = self._pace_key(host)
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._host_last.get(host, 0) + self._delay_for(host) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_last[host] = time.monotonic()

    async def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                r = await self.http.get(base + "/robots.txt", timeout=10)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:
                    rp = None  # no robots.txt -> allowed
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    async def request(self, method: str, url: str, *, html_page: bool = False, **kw) -> httpx.Response:
        """`html_page=True` for scraping web pages (robots.txt is checked); APIs/feeds skip it."""
        if html_page and self.check_robots and not await self._allowed(url):
            raise RobotsDisallowed(url)
        host = urlsplit(url).netloc
        for attempt in range(1, MAX_ATTEMPTS_429 + 1):
            async with self.sem:                   # the slot is released while we wait between attempts
                await self._wait_host(host)
                try:
                    resp = await self.http.request(method, url, **kw)
                except httpx.TransportError:
                    if attempt >= MAX_ATTEMPTS:
                        raise
                    resp = None
            if resp is None:
                await asyncio.sleep(min(30, 2 ** attempt))
                continue
            if resp.status_code == 429:            # too many requests: slow this site down and wait as asked
                key = self._pace_key(host)
                self._slow[key] = min(MAX_HOST_DELAY, max(self._delay_for(host), 1.0) * 2)
                if attempt >= MAX_ATTEMPTS_429:
                    resp.raise_for_status()
                await asyncio.sleep(_retry_after(resp, 10.0 * attempt))
                continue
            if resp.status_code in (500, 502, 503, 504):
                if attempt >= MAX_ATTEMPTS:
                    resp.raise_for_status()
                await asyncio.sleep(min(30, 2 ** attempt))
                continue
            return resp
        raise RuntimeError("unreachable")  # pragma: no cover

    async def get(self, url: str, **kw) -> httpx.Response:
        return await self.request("GET", url, **kw)

    async def post(self, url: str, **kw) -> httpx.Response:
        return await self.request("POST", url, **kw)
