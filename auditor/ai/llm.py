"""The only route to the LLM (plan 5.5, 5.6, 5.8).

- Host lock: the Groq client is built with a fixed base URL and refuses any host but
  api.groq.com, including one set through the GROQ_BASE_URL environment variable.
- Temperature 0, a fixed seed, and JSON output that must match a schema. The reply is
  validated with pydantic; invalid JSON or a schema mismatch gets one retry.
- Calls are spaced to stay under the requests-per-minute and tokens-per-minute limits.
  On 429 the client waits for retry-after, up to twice. A wait longer than a minute, or a
  message about a daily limit, means the quota is spent: LLMQuotaError, and the caller
  marks the AI stage partial instead of failing the run.
- Cache: sha256(model + prompt version + schema version + input) -> reply, as JSON files.
  A re-run of the same site gives the same AI results because it reads the cache.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

import groq
from pydantic import BaseModel, ValidationError

from auditor import config

# Models that accept json_schema with strict: true (console.groq.com/docs/structured-outputs).
# Other models get json_object mode with the schema written into the prompt.
STRICT_SCHEMA_MODELS = {"openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"}


class LLMError(Exception):
    """The call failed; the task that made it is marked partial."""


class LLMUnavailable(LLMError):
    """No API key, a rejected key, or offline mode with no cached reply."""


class LLMQuotaError(LLMError):
    """Rate limit still hit after the retries, or the daily quota is used up."""


class RateLimited(Exception):
    def __init__(self, retry_after: float | None, message: str):
        super().__init__(message)
        self.retry_after = retry_after
        self.message = message


class Transport(Protocol):
    def __call__(self, messages: list[dict], schema_name: str, schema: dict, strict: bool) -> tuple[str, int]:
        """Send one chat request; return (reply text, total tokens used)."""


def strict_schema(model: type[BaseModel]) -> dict:
    """The pydantic schema in the form strict mode needs: refs inlined, every property
    required, no extra properties."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def fix(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return fix(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            node = {k: fix(v) for k, v in node.items() if k not in ("title", "default")}
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            return node
        if isinstance(node, list):
            return [fix(v) for v in node]
        return node

    return fix(raw)


def check_host(base_url: str) -> str:
    host = urlsplit(base_url).hostname
    if host != config.LLM_ALLOWED_HOST:
        raise LLMError(f"refusing to send prompts to {host!r}: only {config.LLM_ALLOWED_HOST} is allowed")
    return base_url


class GroqTransport:
    def __init__(self, api_key: str, model: str):
        env_url = os.getenv("GROQ_BASE_URL")
        if env_url:
            check_host(env_url)
        self.model = model
        self.client = groq.Groq(
            api_key=api_key,
            base_url=check_host(config.LLM_BASE_URL),
            max_retries=0,  # 429s and retries are handled here, so they are counted and capped
            timeout=config.LLM_TIMEOUT_S,
        )
        check_host(str(self.client.base_url))

    def __call__(self, messages: list[dict], schema_name: str, schema: dict, strict: bool) -> tuple[str, int]:
        if strict:
            fmt = {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}}
        else:
            fmt = {"type": "json_object"}
        extra: dict[str, Any] = {}
        if self.model.startswith("openai/gpt-oss"):
            extra = {"reasoning_effort": config.LLM_REASONING_EFFORT, "include_reasoning": False}
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0,
                seed=0,
                max_completion_tokens=config.LLM_MAX_OUTPUT_TOKENS,
                response_format=fmt,
                **extra,
            )
        except groq.RateLimitError as exc:
            value = exc.response.headers.get("retry-after") if exc.response is not None else None
            try:
                retry_after = float(value) if value else None
            except ValueError:
                retry_after = None
            raise RateLimited(retry_after, str(exc)) from exc
        except groq.AuthenticationError as exc:
            raise LLMUnavailable("Groq rejected the API key (check GROQ_API_KEY in .env)") from exc
        except groq.APIConnectionError as exc:  # includes timeouts
            raise LLMError(f"could not reach {config.LLM_ALLOWED_HOST}: {exc}") from exc
        except groq.APIStatusError as exc:
            raise LLMError(f"Groq returned {exc.status_code}: {exc.message}") from exc
        text = resp.choices[0].message.content or ""
        used = resp.usage.total_tokens if resp.usage else 0
        return text, used


@dataclass
class CallRecord:
    task: str
    prompt_version: str
    cached: bool
    tokens: int


class LLM:
    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        cache_dir: Path | None | bool = True,
        offline: bool | None = None,
        transport: Transport | None = None,
        requests_per_min: int | None = None,
        tokens_per_min: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        """Unset arguments come from config (read now, so tests can change config).
        cache_dir=None turns the cache off; True means config.LLM_CACHE_DIR."""
        self.model = model or config.AUDIT_MODEL
        self.cache_dir = config.LLM_CACHE_DIR if cache_dir is True else (cache_dir or None)
        self.offline = config.LLM_OFFLINE if offline is None else offline
        self._api_key = config.GROQ_API_KEY if api_key is None else api_key
        self._transport = transport
        self.requests_per_min = requests_per_min or config.LLM_REQUESTS_PER_MIN
        self.tokens_per_min = tokens_per_min or config.LLM_TOKENS_PER_MIN
        self._clock = clock
        self._sleep = sleep
        self._window: deque[tuple[float, int]] = deque()  # (time sent, tokens) of the last minute
        self.calls = 0  # requests sent to the API, retries included
        self.cache_hits = 0
        self.tokens = 0
        self.waited_s = 0.0
        self.records: list[CallRecord] = []
        self.blocked: LLMError | None = None  # set once the key is missing or the quota is spent

    # -- public -------------------------------------------------------------------------

    def complete(
        self,
        *,
        task: str,
        prompt_version: str,
        system: str,
        user: str,
        output: type[BaseModel],
        schema_version: str = "1",
        bypass_cache: bool = False,
    ) -> BaseModel:
        """One JSON reply matching `output`, from the cache or the API."""
        key = self.cache_key(prompt_version, schema_version, system, user)
        if not bypass_cache:
            cached = self._read_cache(key, output)
            if cached is not None:
                self.cache_hits += 1
                self.records.append(CallRecord(task, prompt_version, True, 0))
                return cached
        if self.offline:
            raise LLMUnavailable(f"offline mode and no cached reply for {task} ({prompt_version})")
        if self.blocked is not None:
            # No key, or the quota is spent: later calls would fail the same way. Cached
            # replies above are still served, so a re-run picks up where this one stopped.
            raise type(self.blocked)(str(self.blocked))

        strict = self.model in STRICT_SCHEMA_MODELS
        schema = strict_schema(output)
        if not strict:
            system = f"{system}\n\nReply with one JSON object matching this JSON Schema:\n{json.dumps(schema)}"
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

        try:
            result, used = self._send_and_validate(messages, output, schema, strict)
        except (LLMQuotaError, LLMUnavailable) as exc:
            self.blocked = exc
            raise
        self.records.append(CallRecord(task, prompt_version, False, used))
        self._write_cache(key, task, prompt_version, schema_version, result)
        return result

    def cache_key(self, prompt_version: str, schema_version: str, system: str, user: str) -> str:
        payload = json.dumps([self.model, prompt_version, schema_version, system, user], ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # -- sending ------------------------------------------------------------------------

    def _transport_or_build(self) -> Transport:
        if self._transport is None:
            if not self._api_key:
                raise LLMUnavailable("GROQ_API_KEY is not set (see .env.example)")
            self._transport = GroqTransport(self._api_key, self.model)
        return self._transport

    def _send_and_validate(self, messages, output, schema, strict):
        total = 0
        for attempt in (1, 2):
            text, used = self._send(messages, schema, strict, output.__name__)
            total += used
            try:
                return output.model_validate_json(text), total
            except ValidationError as exc:
                if attempt == 2:
                    raise LLMError(f"reply did not match the {output.__name__} schema twice: {exc.errors()[:2]}") from exc
                messages = messages + [
                    {"role": "assistant", "content": text[:4000]},
                    {"role": "user", "content": "That reply was not valid JSON for the schema "
                                                f"({str(exc)[:300]}). Reply again with the JSON object only."},
                ]
        raise AssertionError("unreachable")

    def _send(self, messages: list[dict], schema: dict, strict: bool, name: str) -> tuple[str, int]:
        transport = self._transport_or_build()
        estimate = sum(len(m["content"]) for m in messages) // 4 + 800
        for attempt in range(config.LLM_RETRIES_ON_429 + 1):
            self._throttle(estimate)
            self.calls += 1
            sent_at = self._clock()
            try:
                text, used = transport(messages, name, schema, strict)
            except RateLimited as exc:
                self._window.append((sent_at, estimate))
                wait = exc.retry_after if exc.retry_after is not None else 10.0
                daily = "per day" in exc.message.lower()
                if daily or wait > config.LLM_MAX_WAIT_ON_429_S:
                    raise LLMQuotaError(f"Groq quota used up ({'daily limit' if daily else f'retry after {wait:.0f} s'})") from exc
                if attempt == config.LLM_RETRIES_ON_429:
                    raise LLMQuotaError(f"Groq still rate-limited after {attempt} retries") from exc
                self._wait(wait)
                continue
            self._window.append((sent_at, used or estimate))
            self.tokens += used
            return text, used
        raise AssertionError("unreachable")

    def _throttle(self, estimate: int) -> None:
        """Wait until one more request of `estimate` tokens fits in the last minute."""
        while True:
            now = self._clock()
            while self._window and now - self._window[0][0] >= 60.0:
                self._window.popleft()
            used = sum(t for _, t in self._window)
            if not self._window or (
                len(self._window) < self.requests_per_min and used + estimate <= self.tokens_per_min
            ):
                return
            self._wait(60.0 - (now - self._window[0][0]) + 0.05)

    def _wait(self, seconds: float) -> None:
        seconds = max(0.0, seconds)
        self.waited_s += seconds
        self._sleep(seconds)

    # -- cache --------------------------------------------------------------------------

    def _read_cache(self, key: str, output: type[BaseModel]) -> BaseModel | None:
        if self.cache_dir is None:
            return None
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            return output.model_validate(json.loads(path.read_text(encoding="utf-8"))["reply"])
        except (ValueError, KeyError, ValidationError):
            return None  # an unreadable or outdated entry is a miss

    def _write_cache(self, key, task, prompt_version, schema_version, result: BaseModel) -> None:
        if self.cache_dir is None:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        entry = {"model": self.model, "task": task, "prompt_version": prompt_version,
                 "schema_version": schema_version, "reply": result.model_dump(mode="json")}
        (self.cache_dir / f"{key}.json").write_text(json.dumps(entry, indent=1, ensure_ascii=False), encoding="utf-8")
