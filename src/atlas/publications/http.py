"""Credential-free request indexing, bounded bodies and persistent cooldowns."""

import hashlib
import json
import os
import time
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from dotenv import load_dotenv

from atlas.fetch import AccessBlocked, Fetcher


@dataclass
class Settings:
    version: int = 1
    cache_dir: str = "data/cache/publications"
    max_publications: int = 5
    max_works: int = 50
    identity_pages: int = 4
    identity_depth: int = 3
    abstract_pages: int = 3
    api_interval: float = 1
    html_interval: float = 3
    timeout: float = 20
    max_html_bytes: int = 2097152
    max_api_bytes: int = 16777216
    author_days: int = 30
    work_days: int = 30
    work_list_days: int = 7
    negative_hours: int = 24
    identity_sources: dict = field(default_factory=dict)

    def __post_init__(self):
        if (
            self.version != 1
            or not 1 <= self.max_publications <= 5
            or not 1 <= self.max_works <= 50
        ):
            raise ValueError("Unsupported publications config or collection bounds")
        if (
            not 1 <= self.identity_pages <= 6
            or not 0 <= self.identity_depth <= 3
            or not 1 <= self.abstract_pages <= 3
        ):
            raise ValueError("Page limits exceed supported bounds")
        if self.api_interval < 1 or self.html_interval < 3 or not 0 < self.timeout <= 20:
            raise ValueError("Request intervals/timeouts outside supported bounds")
        if not 0 < self.max_html_bytes <= 2097152:
            raise ValueError("HTML size limit exceeds 2 MiB")
        if not 0 < self.max_api_bytes <= 16777216:
            raise ValueError("API size limit exceeds 16 MiB")
        if min(self.author_days, self.work_days, self.work_list_days, self.negative_hours) <= 0:
            raise ValueError("Cache lifetimes must be positive")
        if not isinstance(self.identity_sources, dict):
            raise ValueError("identity_sources must be a mapping of reviewed profiles")
        for profile, source in self.identity_sources.items():
            if (
                not isinstance(source, dict)
                or not isinstance(source.get("reason"), str)
                or not source.get("reason", "").strip()
                or set(source) - {"profiles", "names", "reason"}
            ):
                raise ValueError("Invalid reviewed supplementary identity source")
            for key in ("profiles", "names"):
                if not isinstance(source.get(key, []), list) or not all(
                    isinstance(value, str) and value.strip() for value in source.get(key, [])
                ):
                    raise ValueError(
                        "Supplementary source names and profiles must be lists of text"
                    )
            if len(source.get("profiles", [])) > 3:
                raise ValueError("At most three supplementary profiles are supported")
            for url in [profile, *source.get("profiles", [])]:
                parsed = urlsplit(url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
                    raise ValueError("Supplementary identity sources need public HTTP(S) URLs")

    @classmethod
    def load(cls, path):
        return cls(**tomllib.loads(Path(path).read_text()))


class Unavailable(RuntimeError):
    pass


class Cooldown(Unavailable):
    pass


@dataclass
class Document:
    url: str
    final_url: str
    body: bytes
    content_type: str
    digest: str
    observed_at: str
    cached: bool

    @property
    def text(self):
        return self.body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.body)

    def evidence(self):
        return {
            "source_url": self.final_url,
            "content_hash": self.digest,
            "observed_at": self.observed_at,
        }


def canonical(url):
    p = urlsplit(url)
    pairs = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in ("api_key", "access_token", "token")
    ]
    return urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), p.path or "/", urlencode(sorted(pairs)), "")
    )


def retry_seconds(headers, fallback):
    value = headers.get("Retry-After", "")
    try:
        return max(0, float(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError):
            return fallback


class CachedHTTP:
    external = True

    def __init__(self, settings, *, offline=False, refresh=False, key=None, client=None):
        self.settings = settings
        self.offline = offline
        self.refresh = refresh
        self.cache = Path(settings.cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        load_dotenv(Path(".env"), override=False)
        self.key = key if key is not None else os.getenv("OPENALEX_API_KEY")
        self.client = client or httpx.Client(
            timeout=settings.timeout,
            follow_redirects=False,
            headers={"User-Agent": "AtlasLabFinder/0.1 (publication metadata collector)"},
        )
        self.stats = {"requests": 0, "cache_hits": 0, "negative_cache_hits": 0, "offline_misses": 0}
        self.memo = {}

    def close(self):
        self.client.close()

    def _path(self, category, value):
        return self.cache / (category + "-" + hashlib.sha256(value.encode()).hexdigest() + ".json")

    def _load(self, path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, path, value):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value))
        tmp.replace(path)

    def _document(self, url, entry):
        try:
            body = (self.cache / entry["body"]).read_bytes()
            if hashlib.sha256(body).hexdigest() != entry["digest"]:
                return None
            return Document(
                url,
                entry["final_url"],
                body,
                entry["content_type"],
                entry["digest"],
                entry["observed_at"],
                True,
            )
        except (OSError, KeyError):
            return None

    def get(self, url, *, days=30, html=False, robots=False):
        url = canonical(url)
        if url in self.memo:
            value = self.memo[url]
            if isinstance(value, Exception):
                raise value
            self.stats["cache_hits"] += 1
            return value
        index = self._path("request", url)
        entry = self._load(index)
        previous = self._document(url, entry)
        if previous and (
            self.offline or (not self.refresh and entry.get("expires_at", 0) > time.time())
        ):
            self.stats["cache_hits"] += 1
            self.memo[url] = previous
            return previous
        if entry.get("retry_at", 0) > time.time() and not self.offline and not self.refresh:
            self.stats["negative_cache_hits"] += 1
            if previous:
                self.memo[url] = previous
                return previous
            error = Unavailable(entry.get("error", "Cached request failure"))
            self.memo[url] = error
            raise error
        if self.offline:
            self.stats["offline_misses"] += 1
            raise Unavailable("Offline cache miss: " + url)
        if urlsplit(url).hostname == "api.openalex.org" and not self.key:
            raise Unavailable("OPENALEX_API_KEY is required for live OpenAlex requests")
        try:
            doc = self._download(url, html=html, robots=robots)
            body_name = doc.digest + ".body"
            body_path = self.cache / body_name
            if not body_path.exists():
                body_path.write_bytes(doc.body)
            self._save(
                index,
                {
                    "body": body_name,
                    "digest": doc.digest,
                    "final_url": doc.final_url,
                    "content_type": doc.content_type,
                    "observed_at": doc.observed_at,
                    "expires_at": time.time() + days * 86400,
                },
            )
            if canonical(doc.final_url) != url:
                self._save(self._path("request", canonical(doc.final_url)), self._load(index))
                self.memo[canonical(doc.final_url)] = doc
            self.memo[url] = doc
            return doc
        except (Unavailable, AccessBlocked, httpx.HTTPError, OSError, ValueError) as error:
            message = type(error).__name__ + ": " + str(error)
            # Request URLs omit credentials; redact keys from stored errors.
            if self.key:
                message = message.replace(self.key, "[REDACTED]")
            if not isinstance(error, Cooldown):
                entry.update(
                    error=message, retry_at=time.time() + self.settings.negative_hours * 3600
                )
                self._save(index, entry)
            if previous:
                self.memo[url] = previous
                return previous
            failure = Cooldown(message) if isinstance(error, Cooldown) else Unavailable(message)
            self.memo[url] = failure
            raise failure from None

    def _robots(self, url):
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        try:
            doc = self.get(origin + "/robots.txt", days=1, robots=True)
            lines = doc.text.splitlines()
            if "<html" in doc.text.lower():
                raise Unavailable("Invalid robots response")
        except Unavailable as error:
            if "HTTP 404" not in str(error):
                raise
            lines = ["User-agent: *", "Disallow:"]
        rules = RobotFileParser()
        rules.parse(lines)
        if not rules.can_fetch("AtlasLabFinder", url):
            raise Unavailable("robots.txt disallows " + url)
        rate = rules.request_rate("AtlasLabFinder")
        delay = max(
            self.settings.html_interval,
            rules.crawl_delay("AtlasLabFinder") or 0,
            rate.seconds / rate.requests if rate and rate.requests else 0,
        )
        if delay > 30:
            raise Unavailable("robots.txt requires a longer collection interval")
        return delay

    def _download(self, url, *, html, robots):
        original = url
        for _ in range(6):
            api = urlsplit(url).hostname in ("api.openalex.org", "www.ebi.ac.uk") and not html
            if not api:
                Fetcher.check_url(self, url)
            interval = self.settings.api_interval if api else self.settings.html_interval
            if html and not robots:
                interval = self._robots(url)
            host = urlsplit(url).hostname
            state_path = self._path("host", host)
            state = self._load(state_path)
            for attempt in range(3):
                wait = max(0, state.get("next_at", 0) - time.time())
                if wait > 30:
                    raise Cooldown("Host cooldown: " + host)
                time.sleep(wait)
                self._save(state_path, {"next_at": time.time() + interval})
                headers = {}
                if host == "api.openalex.org":
                    headers["Authorization"] = "Bearer " + self.key
                try:
                    with self.client.stream("GET", url, headers=headers) as response:
                        self.stats["requests"] += 1
                        status = response.status_code
                        if status in (429, 500, 502, 503, 504):
                            delay = retry_seconds(
                                response.headers, 300 if status == 429 else 2**attempt
                            )
                            self._save(state_path, {"next_at": time.time() + max(interval, delay)})
                            state = self._load(state_path)
                            if status == 429 or delay > 30:
                                raise Cooldown("HTTP " + str(status) + " host cooldown: " + host)
                            if attempt < 2:
                                continue
                        if response.is_redirect:
                            destination = canonical(urljoin(url, response.headers["location"]))
                            if api and urlsplit(destination).hostname != host:
                                raise Unavailable("Cross-host API redirect rejected")
                            url = destination
                            break
                        if status != 200:
                            raise Unavailable("HTTP " + str(status) + ": " + url)
                        if api:
                            remaining = response.headers.get("X-RateLimit-Remaining-USD")
                            if remaining is None:
                                remaining = response.headers.get("X-RateLimit-Remaining")
                            try:
                                depleted = remaining is not None and float(remaining) <= 0
                                reset = float(response.headers.get("X-RateLimit-Reset", "300"))
                                if reset > 1_000_000_000:
                                    reset -= time.time()
                            except ValueError:
                                depleted, reset = False, 300
                            if depleted:
                                self._save(
                                    state_path, {"next_at": time.time() + max(interval, reset)}
                                )
                        content_type = response.headers.get("content-type", "").lower()
                        if html and not any(
                            t in content_type for t in ("text/html", "application/xhtml")
                        ):
                            raise Unavailable("Not an HTML page: " + url)
                        chunks = []
                        size = 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            limit = (
                                self.settings.max_api_bytes if api else self.settings.max_html_bytes
                            )
                            if size > limit:
                                raise Unavailable("Response exceeds configured body limit")
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        return Document(
                            original,
                            url,
                            body,
                            content_type,
                            hashlib.sha256(body).hexdigest(),
                            datetime.now(UTC).isoformat(),
                            False,
                        )
                except httpx.TransportError:
                    if attempt == 2:
                        raise Unavailable("Transport failure: " + url) from None
                    state = {"next_at": time.time() + max(interval, 2**attempt)}
            else:
                raise Unavailable("Transient request attempts exhausted: " + url)
        raise Unavailable("Redirect limit exceeded: " + original)

    def api(self, path, params=None, *, days=30):
        url = "https://api.openalex.org/" + path.lstrip("/")
        if params:
            url += "?" + urlencode(params)
        doc = self.get(url, days=days)
        value = doc.json()
        if not isinstance(value, dict) or "error" in value:
            raise Unavailable("Invalid OpenAlex response")
        if "results" in value and not value["results"] and not doc.cached:
            index = self._path("request", canonical(url))
            entry = self._load(index)
            entry["expires_at"] = time.time() + self.settings.negative_hours * 3600
            self._save(index, entry)
        return value, doc

    def config(self):
        return asdict(self.settings)
