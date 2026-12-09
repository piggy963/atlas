"""Bounded, host-restricted fetching with a content-addressed response cache."""

import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from atlas.config import Source
from atlas.db import now

USER_AGENT = "AtlasLabFinder/0.1 (academic directory prototype)"


class AccessBlocked(RuntimeError):
    pass


@dataclass
class Page:
    requested_url: str
    final_url: str
    observed_at: str
    status_code: int
    content_hash: str
    cache_path: str
    content_type: str
    text: str


def cache_page(cache: Path, body: bytes) -> tuple[str, str]:
    digest = hashlib.sha256(body).hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{digest}.html"
    if not path.exists():
        path.write_bytes(body)
    return digest, str(path)


class Fetcher:
    def __init__(self, source: Source, cache: Path):
        self.source = source
        self.cache = cache
        self.client = httpx.Client(
            timeout=source.timeout,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )
        self.last_request = 0.0
        self.robots: dict[str, RobotFileParser] = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.client.close()

    def check_url(self, url: str) -> None:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in self.source.allowed_hosts
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise AccessBlocked(f"URL outside configured HTTPS hosts: {url}")

    def request(self, url: str) -> httpx.Response:
        self.check_url(url)
        for attempt in range(3):
            time.sleep(max(0, self.source.request_delay - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            try:
                response = self.client.get(url)
            except httpx.TransportError:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
                continue
            if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                return response
            retry = response.headers.get("Retry-After", "")
            try:
                delay = float(retry)
            except ValueError:
                try:
                    delay = (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds()
                except (ValueError, TypeError):
                    delay = 2**attempt
            if delay > 30:
                raise AccessBlocked("Server requested a longer pause; retry in a later run")
            time.sleep(max(0, delay))
        raise RuntimeError("unreachable")

    def check_robots(self, url: str) -> None:
        self.check_url(url)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            response = self.request(origin + "/robots.txt")
            if response.status_code == 404:
                lines = ["User-agent: *", "Disallow:"]
            elif response.status_code == 200:
                lines = response.text.splitlines()
            else:
                raise AccessBlocked(f"Cannot establish robots policy: HTTP {response.status_code}")
            rules = RobotFileParser()
            rules.parse(lines)
            self.robots[origin] = rules
        rules = self.robots[origin]
        if not rules.can_fetch(USER_AGENT, url):
            raise AccessBlocked(f"robots.txt disallows {url}")
        delay = rules.crawl_delay(USER_AGENT)
        rate = rules.request_rate(USER_AGENT)
        interval = rate.seconds / rate.requests if rate and rate.requests else 0
        wait = max(delay or 0, interval, self.source.request_delay)
        if wait > 30:
            raise AccessBlocked("robots policy requires a longer collection interval")
        time.sleep(max(0, wait - (time.monotonic() - self.last_request)))

    def fetch(self, url: str) -> Page:
        requested = url
        for _ in range(6):
            self.check_robots(url)
            response = self.request(url)
            if response.is_redirect:
                url = str(response.url.join(response.headers["location"]))
                continue
            digest, path = cache_page(self.cache, response.content)
            return Page(
                requested,
                str(response.url),
                now(),
                response.status_code,
                digest,
                path,
                response.headers.get("content-type", ""),
                response.text,
            )
        raise AccessBlocked("Redirect limit exceeded")
