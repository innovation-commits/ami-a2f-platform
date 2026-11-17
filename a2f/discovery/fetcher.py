"""Responsible fetching: robots.txt, per-domain rate limits, size and time caps, error classification.

Never bypasses access controls: no login, no CAPTCHA handling, no header spoofing. The crawler identifies
itself with a configurable User-Agent that should include a monitored contact address.
"""
from __future__ import annotations

import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from a2f.config import get_settings
from a2f.db import DB


class TransientFetchError(Exception):
    """Retry later with backoff (timeouts, 5xx, 429, connection errors)."""


class PermanentFetchError(Exception):
    """Do not retry automatically (404/410, 401/403 access controlled, unsupported content)."""

    def __init__(self, msg: str, status: int | None = None, kind: str = "failing"):
        super().__init__(msg)
        self.status, self.kind = status, kind


class RateLimited(Exception):
    def __init__(self, wait_until: datetime):
        super().__init__(f"domain rate limit until {wait_until.isoformat()}")
        self.wait_until = wait_until


class RobotsDisallowed(Exception):
    pass


@dataclass
class FetchResult:
    url: str
    status: int
    text: str
    content_type: str


class HttpFetcher:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        s = get_settings()
        self.ua = s.crawler_user_agent
        self.max_bytes = s.crawler_max_bytes
        self.client = httpx.Client(timeout=s.crawler_timeout_seconds, follow_redirects=True,
                                   headers={"User-Agent": self.ua, "Accept": "text/html,application/xhtml+xml,application/xml,application/json,application/rss+xml;q=0.9,*/*;q=0.5"},
                                   transport=transport)

    def get(self, url: str) -> FetchResult:
        try:
            r = self.client.get(url)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise TransientFetchError(f"network error: {e.__class__.__name__}: {e}") from e
        if r.status_code in (429,) or r.status_code >= 500:
            raise TransientFetchError(f"HTTP {r.status_code}")
        if r.status_code in (404, 410):
            raise PermanentFetchError(f"HTTP {r.status_code}: page not found", r.status_code, "dead_link")
        if r.status_code in (401, 403):
            raise PermanentFetchError(f"HTTP {r.status_code}: access controlled; not bypassed", r.status_code, "blocked")
        if r.status_code >= 400:
            raise PermanentFetchError(f"HTTP {r.status_code}", r.status_code)
        body = r.content[: self.max_bytes]
        return FetchResult(str(r.url), r.status_code, body.decode(r.encoding or "utf-8", errors="replace"),
                           r.headers.get("content-type", ""))


def check_robots(db: DB, fetcher: HttpFetcher, url: str) -> None:
    """Fetch and cache robots.txt (24h). Missing robots.txt (404) means allowed; 5xx means do not crawl now."""
    u = urlparse(url)
    domain = u.netloc.lower()
    st = db.one("SELECT * FROM domain_state WHERE domain = :d", d=domain)
    now = datetime.now(timezone.utc)
    if not st or not st["robots_fetched_at"] or now - st["robots_fetched_at"] > timedelta(hours=24):
        robots_url = f"{u.scheme}://{u.netloc}/robots.txt"
        try:
            res = fetcher.get(robots_url)
            body, status = res.text, "ok"
        except PermanentFetchError as e:
            body, status = "", ("none" if e.status in (404, 410) else f"error:{e.status}")
        except TransientFetchError as e:
            raise TransientFetchError(f"robots.txt unavailable: {e}") from e
        db.exec("""INSERT INTO domain_state(domain, robots_txt, robots_fetched_at, robots_status) VALUES (:d, :b, now(), :s)
                   ON CONFLICT (domain) DO UPDATE SET robots_txt = EXCLUDED.robots_txt, robots_fetched_at = now(),
                   robots_status = EXCLUDED.robots_status""", d=domain, b=body, s=status)
        st = {"robots_txt": body, "robots_status": status}
    if str(st["robots_status"]).startswith("error:4"):
        raise RobotsDisallowed(f"robots.txt returned {st['robots_status']}; treating site as not permitting crawling")
    rp = urllib.robotparser.RobotFileParser()
    rp.parse((st["robots_txt"] or "").splitlines())
    if not rp.can_fetch(fetcher.ua, url):
        raise RobotsDisallowed(f"robots.txt disallows {url} for this crawler")


def reserve_slot(db: DB, url: str, min_interval_seconds: int) -> None:
    """Per-domain politeness: one request per min_interval. Raises RateLimited if the slot is taken."""
    domain = urlparse(url).netloc.lower()
    db.exec("INSERT INTO domain_state(domain) VALUES (:d) ON CONFLICT DO NOTHING", d=domain)
    row = db.one("SELECT next_allowed_at FROM domain_state WHERE domain = :d FOR UPDATE", d=domain)
    now = datetime.now(timezone.utc)
    if row["next_allowed_at"] > now:
        raise RateLimited(row["next_allowed_at"])
    db.exec("UPDATE domain_state SET next_allowed_at = :n WHERE domain = :d",
            n=now + timedelta(seconds=min_interval_seconds), d=domain)
