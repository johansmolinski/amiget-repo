# SPDX-License-Identifier: GPL-3.0-or-later
"""Polite HTTP fetching: robots.txt (with ``*``/``$`` wildcards), delay, on-disk cache."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .. import __version__

__all__ = ["FetchError", "PoliteFetcher", "RobotsRules", "USER_AGENT"]

USER_AGENT = f"amiget-repo/{__version__} (+https://amiget.org)"
UA_TOKEN = "amiget-repo"
MAX_RESPONSE = 64 * 1024 * 1024


class FetchError(Exception):
    pass


@dataclass
class RobotsRules:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)

    @classmethod
    def parse(cls, text: str, agent: str = UA_TOKEN) -> RobotsRules:
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, value = (s.strip() for s in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if in_rules:
                    groups.append((agents, rules))
                    agents, rules, in_rules = [], [], False
                agents.append(value.lower())
            elif key in ("allow", "disallow"):
                in_rules = True
                if value or key == "allow":
                    rules.append((key == "allow", value))
        if agents:
            groups.append((agents, rules))
        specific = [r for a, r in groups if any(x != "*" and x in agent.lower() for x in a)]
        if specific:
            return cls([r for rs in specific for r in rs])
        star = [r for a, r in groups if "*" in a]
        return cls([r for rs in star for r in rs])

    @staticmethod
    def _regex(pattern: str) -> re.Pattern[str]:
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        rx = ".*".join(re.escape(part) for part in body.split("*"))
        return re.compile(rx + ("$" if anchored else ""))

    def allowed(self, path: str) -> bool:
        best_len = -1
        best_allow = True
        for allow, pat in self.rules:
            if pat == "":
                continue
            if self._regex(pat).match(path):
                ln = len(pat)
                if ln > best_len or (ln == best_len and allow):
                    best_len, best_allow = ln, allow
        return best_allow


class PoliteFetcher:
    """Sequential (single connection) fetcher with delay, robots.txt and a disk cache."""

    def __init__(
        self,
        cache_dir: Path,
        delay: float = 1.5,
        offline: bool = False,
        timeout: float = 60.0,
        user_agent: str = USER_AGENT,
    ) -> None:
        if delay < 1.0:
            raise ValueError("delay must be at least 1 second")
        self.cache_dir = cache_dir
        self.delay = delay
        self.offline = offline
        self.timeout = timeout
        self.user_agent = user_agent
        self._last = 0.0
        self._robots: dict[str, RobotsRules] = {}
        self.requests = 0
        self.cache_hits = 0

    def _cache_path(self, url: str) -> Path:
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / h[:2] / h

    def _wait(self) -> None:
        now = time.monotonic()
        if self._last and now - self._last < self.delay:
            time.sleep(self.delay - (now - self._last))
        self._last = time.monotonic()

    def _raw_get(self, url: str) -> tuple[int, bytes]:
        if self.offline:
            raise FetchError(f"offline and not cached: {url}")
        self._wait()
        self.requests += 1
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                data = resp.read(MAX_RESPONSE + 1)
                if len(data) > MAX_RESPONSE:
                    raise FetchError(f"{url}: response larger than {MAX_RESPONSE} bytes")
                return resp.status, data
        except urllib.error.HTTPError as e:
            return e.code, b""
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FetchError(f"{url}: {e}") from None

    def robots(self, url: str) -> RobotsRules:
        parts = urllib.parse.urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            text = ""
            try:
                status, data = self.get(
                    base + "/robots.txt", check_robots=False, allow_status=(200, 404, 410)
                )
                if status == 200:
                    text = data.decode("utf-8", errors="replace")
            except FetchError:
                text = ""
            self._robots[base] = RobotsRules.parse(text)
        return self._robots[base]

    def allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return self.robots(url).allowed(path)

    def get(
        self, url: str, check_robots: bool = True, allow_status: tuple[int, ...] = (200,)
    ) -> tuple[int, bytes]:
        if check_robots and not self.allowed(url):
            raise FetchError(f"robots.txt disallows {url}")
        cp = self._cache_path(url)
        meta = cp.with_suffix(".json")
        if cp.is_file() and meta.is_file():
            self.cache_hits += 1
            status = json.loads(meta.read_text(encoding="utf-8")).get("status", 200)
            return int(status), cp.read_bytes()
        status, data = self._raw_get(url)
        if status not in allow_status:
            raise FetchError(f"{url}: HTTP {status}")
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_bytes(data)
        meta.write_text(
            json.dumps(
                {
                    "url": url,
                    "status": status,
                    "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
            ),
            encoding="utf-8",
        )
        return status, data

    def get_bytes(self, url: str) -> bytes:
        return self.get(url)[1]
