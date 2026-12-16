"""Bounded, host-restricted fetching with a content-addressed response cache."""

import hashlib
import ipaddress
import json
import os
import socket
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
    def __init__(self, message, *, host=None, host_wide=False):
        super().__init__(message)
        self.host = host
        self.host_wide = host_wide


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
    acquisition: str = "live"


def cache_page(cache: Path, body: bytes) -> tuple[str, str]:
    digest = hashlib.sha256(body).hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{digest}.html"
    if not path.exists():
        path.write_bytes(body)
    return digest, str(path)


class Fetcher:
    def __init__(self, source: Source, cache: Path, *, external=False):
        self.source = source
        self.external = external
        self.cache = cache
        self.client = httpx.Client(
            timeout=source.timeout,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )
        self.last_request = 0.0
        self.robots: dict[str, RobotFileParser] = {}
        self.interval = source.request_delay
        self.intervals = {}
        cache.mkdir(parents=True, exist_ok=True)

    def _path(self, category: str, key: str) -> Path:
        return self.cache / f"{category}-{hashlib.sha256(key.encode()).hexdigest()}.json"

    def _load(self, path: Path) -> dict:
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, path: Path, value: dict) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        os.replace(temporary, path)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.client.close()

    def check_url(self, url: str) -> None:
        parsed = urlsplit(url)
        if self.external:
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.port not in (None, 80, 443)
            ):
                raise AccessBlocked(f"Unsupported public URL: {url}")
            try:
                addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
            except OSError as error:
                raise AccessBlocked(f"Cannot resolve public host: {parsed.hostname}") from error
            if not addresses or any(
                not ipaddress.ip_address(address[4][0]).is_global for address in addresses
            ):
                raise AccessBlocked(f"Non-public destination: {parsed.hostname}")
            return
        if (
            parsed.scheme != "https"
            or parsed.hostname not in self.source.allowed_hosts
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise AccessBlocked(f"URL outside configured HTTPS hosts: {url}")
        if (
            not any((parsed.path or "/").startswith(prefix) for prefix in self.source.allowed_paths)
            and parsed.path != "/robots.txt"
        ):
            raise AccessBlocked(f"Directory path outside reviewed paths: {url}")

    def request(self, url: str) -> httpx.Response:
        self.check_url(url)
        state_path = self._path("host", str(urlsplit(url).hostname))
        for attempt in range(3):
            state = self._load(state_path)
            wait = max(0, state.get("next_request_at", 0) - time.time())
            if wait > 30:
                raise AccessBlocked(
                    "Host is cooling down; try a later run",
                    host=urlsplit(url).hostname,
                    host_wide=True,
                )
            time.sleep(wait)
            interval = self.intervals.get(urlsplit(url).hostname, self.source.request_delay)
            self._save(state_path, {"next_request_at": time.time() + interval})
            self.last_request = time.monotonic()
            try:
                response = self.client.get(url)
            except httpx.TransportError:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
                continue
            if response.status_code not in (429, 500, 502, 503, 504):
                return response
            retry = response.headers.get("Retry-After", "")
            try:
                delay = float(retry)
            except ValueError:
                try:
                    delay = (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds()
                except (ValueError, TypeError):
                    delay = 2**attempt
            if response.status_code == 429:
                delay = max(delay, 300)
            self._save(state_path, {"next_request_at": time.time() + max(delay, interval)})
            if response.status_code == 429 or delay > 30:
                raise AccessBlocked(
                    "Server requested a pause; host cooldown recorded for later runs",
                    host=urlsplit(url).hostname,
                    host_wide=True,
                )
            if attempt == 2:
                return response
        raise RuntimeError("unreachable")

    def check_robots(self, url: str) -> None:
        self.check_url(url)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            policy_path = self._path("robots", origin)
            cached = self._load(policy_path)
            if cached.get("expires_at", 0) > time.time():
                lines = cached["lines"]
            else:
                robots_url = origin + "/robots.txt"
                for _ in range(6):
                    response = self.request(robots_url)
                    if not response.is_redirect:
                        break
                    robots_url = str(response.url.join(response.headers["location"]))
                else:
                    raise AccessBlocked("Robots redirect limit exceeded")
                if response.status_code == 404:
                    lines = ["User-agent: *", "Disallow:"]
                elif response.status_code == 200 and "<html" not in response.text.lower():
                    lines = response.text.splitlines()
                else:
                    raise AccessBlocked(
                        f"Cannot establish robots policy: HTTP {response.status_code}"
                    )
                self._save(policy_path, {"lines": lines, "expires_at": time.time() + 86400})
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
        self.interval = wait
        self.intervals[parts.hostname] = wait
        # request() enforces this interval across fetcher instances and runs.
        state_path = self._path("host", str(parts.hostname))
        state = self._load(state_path)
        self._save(
            state_path,
            {
                "next_request_at": max(
                    state.get("next_request_at", 0),
                    time.time() + max(0, wait - (time.monotonic() - self.last_request)),
                )
            },
        )

    def fetch(self, url: str) -> Page:
        self.check_url(url)
        index = self._load(self._path("page", url))
        if index.get("expires_at", 0) > time.time():
            body_path = Path(index["cache_path"])
            if body_path.exists():
                self.check_url(index["final_url"])
                body = body_path.read_bytes()
                if hashlib.sha256(body).hexdigest() == index["content_hash"]:
                    return Page(
                        url,
                        index["final_url"],
                        index["observed_at"],
                        200,
                        index["content_hash"],
                        str(body_path),
                        index["content_type"],
                        body.decode(index.get("encoding", "utf-8")),
                        "replay",
                    )
        requested = url
        for _ in range(6):
            self.check_robots(url)
            response = self.request(url)
            if response.is_redirect:
                url = str(response.url.join(response.headers["location"]))
                continue
            digest, path = cache_page(self.cache, response.content)
            page = Page(
                requested,
                str(response.url),
                now(),
                response.status_code,
                digest,
                path,
                response.headers.get("content-type", ""),
                response.text,
            )
            if response.status_code == 200:
                self._save(
                    self._path("page", requested),
                    {
                        "expires_at": time.time() + self.source.cache_hours * 3600,
                        "final_url": page.final_url,
                        "observed_at": page.observed_at,
                        "content_hash": digest,
                        "cache_path": path,
                        "content_type": page.content_type,
                        "encoding": response.encoding or "utf-8",
                    },
                )
            return page
        raise AccessBlocked("Redirect limit exceeded")
