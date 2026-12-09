"""robots.txt parsing and matching per RFC 9309.

Python's urllib.robotparser does not support the * and $ wildcards or the
longest-match rule, so a site's rules could be misread. This module implements
them. It only parses text; fetching goes through safe_client.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from auditor import config


@dataclass(frozen=True)
class Rule:
    allow: bool
    pattern: str
    line: int  # 1-based line number in robots.txt, for evidence

    @property
    def regex(self) -> re.Pattern[str]:
        return _compile(self.pattern)

    def matches(self, path: str) -> bool:
        return self.regex.match(path) is not None

    def __str__(self) -> str:
        return f"{'Allow' if self.allow else 'Disallow'}: {self.pattern}"


@dataclass
class Group:
    agents: list[str]
    rules: list[Rule] = field(default_factory=list)
    start_line: int = 0


_regex_cache: dict[str, re.Pattern[str]] = {}


def _compile(pattern: str) -> re.Pattern[str]:
    if pattern not in _regex_cache:
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in _norm(body))
        _regex_cache[pattern] = re.compile(rx + ("$" if anchored else ""), re.DOTALL)
    return _regex_cache[pattern]


def _norm(path: str) -> str:
    # Compare decoded forms so /caf%C3%A9 and /café match the same rule.
    return unquote(path)


def _path_of(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return _norm(path)


class Robots:
    """Parsed robots.txt for one origin.

    Status handling follows RFC 9309 section 2.3.1:
    2xx parse the file; 4xx (unavailable) allow everything;
    5xx or no response (unreachable) disallow everything.
    """

    def __init__(self, text: str | None, status: int | None, url: str = "", fetched_at: str | None = None):
        self.url = url
        self.status = status
        self.fetched_at = fetched_at
        self.text = (text or "")[: config.MAX_ROBOTS_BYTES]
        self.groups: list[Group] = []
        self.sitemaps: list[str] = []
        if status is None or status >= 500:
            self.mode = "disallow_all"
        elif 400 <= status < 500:
            self.mode = "allow_all"
        else:
            self.mode = "parsed"
            self._parse(self.text)

    def _parse(self, text: str) -> None:
        current: Group | None = None
        last_was_agent = False
        for n, raw in enumerate(text.splitlines(), start=1):
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = Group(agents=[], start_line=n)
                    self.groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow"):
                last_was_agent = False
                if current is None or not value:  # empty Disallow means "no rule"
                    continue
                current.rules.append(Rule(allow=key == "allow", pattern=value, line=n))
            elif key == "sitemap":  # not part of any group
                if value:
                    self.sitemaps.append(value)
            # Other keys (crawl-delay, host, ...) are ignored and do not end a group.

    @property
    def declared_agents(self) -> set[str]:
        return {a for g in self.groups for a in g.agents}

    def rules_for(self, token: str) -> tuple[list[Rule], str | None]:
        """Merged rules of every group naming the token, else of '*' groups.

        Returns the rules and which agent name matched ('*', the token, or None).
        """
        token_l = token.lower()
        named = [g for g in self.groups if token_l in g.agents]
        if named:
            return [r for g in named for r in g.rules], token_l
        star = [g for g in self.groups if "*" in g.agents]
        if star:
            return [r for g in star for r in g.rules], "*"
        return [], None

    def decide(self, token: str, url: str) -> tuple[bool, Rule | None, str | None]:
        """(allowed, deciding rule, matched group agent) for a token and URL."""
        if self.mode == "allow_all":
            return True, None, None
        if self.mode == "disallow_all":
            return False, None, None
        path = _path_of(url)
        if path == "/robots.txt":
            return True, None, None
        rules, matched = self.rules_for(token)
        best: Rule | None = None
        for rule in rules:
            if not rule.matches(path):
                continue
            if best is None or len(rule.pattern) > len(best.pattern) or (
                len(rule.pattern) == len(best.pattern) and rule.allow and not best.allow
            ):
                best = rule
        return (True if best is None else best.allow), best, matched

    @classmethod
    def from_summary(cls, s: dict) -> "Robots":
        return cls(s.get("text"), s.get("status"), s.get("url", ""), s.get("fetched_at"))

    def can_fetch(self, token: str, url: str) -> bool:
        return self.decide(token, url)[0]

    def summary(self) -> dict:
        return {
            "url": self.url,
            "status": self.status,
            "fetched_at": self.fetched_at,
            "mode": self.mode,
            "sitemaps": self.sitemaps,
            "declared_agents": sorted(self.declared_agents),
            "text": self.text,
        }
