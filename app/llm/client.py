"""Centralized, throttled, observable Gemini LLM client with Pacific-date quota handling."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Generic, Protocol, TypeVar
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.config import get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

DEFAULT_LLM_CACHE_DIR = Path("data/cache/llm")
DEFAULT_USAGE_PATH = Path("data/cache/llm_usage.json")
_PACIFIC_TZ = ZoneInfo("America/Los_Angeles")

_RETRY_DELAY_RE = re.compile(
    r"(?:retry\s+in|retryDelay[\"']?\s*[:=]\s*[\"']?)\s*(\d+(?:\.\d+)?)\s*s",
    re.IGNORECASE,
)
_DAILY_QUOTA_MARKERS = (
    "perday",
    "per_day",
    "requestsperday",
    "generaterequestsperday",
    "daily limit",
    "daily quota",
)


class LLMUnavailable(Exception):
    """Raised when all models in the chain are unavailable or exhausted."""


@dataclass
class LLMResponse(Generic[T]):
    """Structured response returned by LLMClient.generate_structured."""

    parsed: T
    model_used: str
    from_cache: bool
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class LLMStats:
    """Thread-safe observability counters (never includes secrets)."""

    calls_made: int = 0
    cache_hits: int = 0
    rate_limit_429_count: int = 0
    server_error_count: int = 0
    timeout_count: int = 0
    retries: int = 0
    fallbacks_used: int = 0
    circuit_open_events: int = 0
    circuit_is_open: bool = False
    calls_by_model: dict[str, int] = field(default_factory=dict)
    failures_by_model: dict[str, int] = field(default_factory=dict)
    rate_limit_429_by_model: dict[str, int] = field(default_factory=dict)
    last_error_by_model: dict[str, str] = field(default_factory=dict)
    tokens_in_by_model: dict[str, int] = field(default_factory=dict)
    tokens_out_by_model: dict[str, int] = field(default_factory=dict)


class TokenBucket:
    """Thread-safe token-bucket rate limiter."""

    def __init__(
        self,
        rpm: int,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._capacity = max(1.0, float(rpm))
        self._rate_per_sec = self._capacity / 60.0
        self._tokens = self._capacity
        self._time = time_fn
        self._sleep = sleep_fn
        self._last = self._time()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until one request token is available."""
        while True:
            with self._lock:
                now = self._time()
                elapsed = max(0.0, now - self._last)
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate_per_sec)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_s = (1.0 - self._tokens) / self._rate_per_sec
            self._sleep(wait_s)


class LLMProtocol(Protocol):
    """Protocol implemented by LLMClient and MockLLM."""

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
        temperature: float = 0.0,
        bypass_cache: bool = False,
        timeout_ms: int | None = None,
    ) -> LLMResponse[T]: ...

    def get_stats(self) -> dict[str, Any]: ...


def build_model_chain(primary: str, fallbacks: list[str]) -> list[str]:
    """Build an ordered, deduplicated model fallback chain."""
    seen: set[str] = set()
    chain: list[str] = []
    for m in [primary, *fallbacks]:
        cleaned = m.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            chain.append(cleaned)
    return chain


def _pacific_date_str(now_utc: datetime) -> str:
    return now_utc.astimezone(_PACIFIC_TZ).date().isoformat()


def _next_midnight_pacific_utc(now_utc: datetime) -> datetime:
    pt = now_utc.astimezone(_PACIFIC_TZ)
    next_day = (pt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return next_day.astimezone(timezone.utc)


def _extract_retry_delay_seconds(exc: Exception) -> float | None:
    match = _RETRY_DELAY_RE.search(str(exc))
    if not match:
        return None
    try:
        return max(0.0, float(match.group(1)))
    except ValueError:
        return None


def _is_429_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "429" in msg or "resource_exhausted" in msg or "rate limit" in msg


def _is_daily_quota_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    if any(marker in msg for marker in _DAILY_QUOTA_MARKERS):
        return True
    if "exceeded your current quota" in msg and _extract_retry_delay_seconds(exc) is None:
        return True
    return False


def _is_timeout_or_504_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(
        tok in msg
        for tok in ("504", "deadline_exceeded", "timed out", "timeout", "readtimeout")
    )


def _is_server_or_availability_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(
        tok in msg
        for tok in (
            "500",
            "502",
            "503",
            "504",
            "404",
            "servererror",
            "overloaded",
            "unavailable",
            "not found",
            "deadline_exceeded",
        )
    )


class LLMClient:
    """Centralized Gemini client with Pacific-date quota, per-role timeouts, fallback, and cache."""

    def __init__(
        self,
        *,
        rpm: int | None = None,
        max_concurrency: int | None = None,
        fallback_models: list[str] | None = None,
        max_attempts: int = 2,
        server_retry_attempts: int = 2,
        deadline_retry_attempts: int = 2,
        backoff_base_seconds: float = 0.6,
        model_cooldown_seconds: float = 30.0,
        circuit_cooldown_seconds: float | None = None,
        daily_exhaustion_hours: float | None = None,
        timeout_ms: int = 20000,
        cache_dir: Path | None = DEFAULT_LLM_CACHE_DIR,
        usage_path: Path | None = DEFAULT_USAGE_PATH,
        use_disk_cache: bool = True,
        time_fn: Callable[[], float] = time.monotonic,
        utc_now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        sleep_fn: Callable[[float], None] = time.sleep,
        sdk_caller: Callable[..., tuple[str, int, int]] | None = None,
    ) -> None:
        settings = get_settings()
        resolved_rpm = rpm if rpm is not None else settings.gemini_rpm
        resolved_conc = (
            max_concurrency if max_concurrency is not None else settings.gemini_max_concurrency
        )
        self._fallback_models = (
            fallback_models if fallback_models is not None else settings.fallback_model_list()
        )
        self._max_attempts = max(1, max_attempts)
        self._server_retry_attempts = max(1, min(self._max_attempts, server_retry_attempts))
        self._deadline_retry_attempts = max(1, min(2, deadline_retry_attempts))
        self._backoff_base = max(0.0, backoff_base_seconds)
        self._model_cooldown = max(0.0, model_cooldown_seconds)
        self._daily_exhaustion_hours = daily_exhaustion_hours
        self._timeout_ms = timeout_ms
        self._time = time_fn
        self._utc_now = utc_now_fn
        self._sleep = sleep_fn
        self._sdk_caller = sdk_caller

        self._bucket = TokenBucket(resolved_rpm, time_fn=time_fn, sleep_fn=sleep_fn)
        self._semaphore = threading.Semaphore(max(1, resolved_conc))
        self._stats_lock = threading.Lock()
        self._stats = LLMStats()
        self._model_failed_at: dict[str, float] = {}

        self._mem_cache: dict[str, str] = {}
        self._use_disk_cache = use_disk_cache
        self._cache_dir = cache_dir
        self._usage_path = usage_path
        self._usage_date: str = _pacific_date_str(self._utc_now())
        self._calls_today: dict[str, int] = {}
        self._exhausted_until: dict[str, str] = {}
        self._load_usage()
        self._genai_clients: dict[int, genai.Client] = {}

    def _load_usage(self) -> None:
        if self._usage_path is None or not self._usage_path.exists():
            return
        try:
            raw = json.loads(self._usage_path.read_text(encoding="utf-8"))
            today_pt = _pacific_date_str(self._utc_now())
            if raw.get("date") == today_pt:
                self._usage_date = today_pt
                self._calls_today = {str(k): int(v) for k, v in (raw.get("calls_today") or {}).items()}
            self._exhausted_until = {
                str(k): str(v) for k, v in (raw.get("exhausted_until") or {}).items()
            }
        except Exception:
            pass

    def _save_usage(self) -> None:
        if self._usage_path is None:
            return
        try:
            self._usage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "date": self._usage_date,
                "calls_today": self._calls_today,
                "exhausted_until": self._exhausted_until,
            }
            self._usage_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _roll_usage_date_if_needed(self) -> None:
        today_pt = _pacific_date_str(self._utc_now())
        if today_pt != self._usage_date:
            self._usage_date = today_pt
            self._calls_today = {}
            self._save_usage()

    def _is_model_exhausted(self, model: str, now_utc: datetime) -> bool:
        iso = self._exhausted_until.get(model)
        if not iso:
            return False
        try:
            until = datetime.fromisoformat(iso)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if now_utc < until:
                return True
            self._exhausted_until.pop(model, None)
            self._save_usage()
            return False
        except ValueError:
            return False

    def _mark_model_exhausted(self, model: str) -> None:
        now_utc = self._utc_now()
        if self._daily_exhaustion_hours is not None:
            until = now_utc + timedelta(hours=self._daily_exhaustion_hours)
        else:
            until = _next_midnight_pacific_utc(now_utc)
        self._exhausted_until[model] = until.isoformat()
        self._save_usage()

    def _get_sdk_client(self, timeout_ms: int) -> genai.Client:
        if timeout_ms not in self._genai_clients:
            try:
                api_key = get_settings().require_gemini_api_key()
            except RuntimeError as exc:
                raise LLMUnavailable(str(exc)) from exc
            self._genai_clients[timeout_ms] = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
        return self._genai_clients[timeout_ms]

    @staticmethod
    def _cache_key(
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[BaseModel],
    ) -> str:
        schema_json = json.dumps(response_schema.model_json_schema(), sort_keys=True)
        raw = f"{model}\n{system_prompt}\n{user_prompt}\n{response_schema.__name__}\n{schema_json}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _read_cache(self, key: str, response_schema: type[T]) -> T | None:
        raw_json = self._mem_cache.get(key)
        if raw_json is None and self._use_disk_cache and self._cache_dir is not None:
            path = self._cache_dir / f"{key}.json"
            if path.exists():
                try:
                    raw_json = path.read_text(encoding="utf-8")
                    self._mem_cache[key] = raw_json
                except OSError:
                    raw_json = None
        if raw_json is None:
            return None
        try:
            return response_schema.model_validate_json(raw_json)
        except Exception:
            return None

    def _write_cache(self, key: str, parsed: BaseModel) -> None:
        raw_json = parsed.model_dump_json()
        self._mem_cache[key] = raw_json
        if self._use_disk_cache and self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                (self._cache_dir / f"{key}.json").write_text(raw_json, encoding="utf-8")
            except OSError:
                pass

    def _invoke_sdk(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
        temperature: float,
        timeout_ms: int,
    ) -> tuple[str, int, int]:
        if self._sdk_caller is not None:
            return self._sdk_caller(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema=response_schema,
                temperature=temperature,
            )

        client = self._get_sdk_client(timeout_ms)
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=temperature,
                response_mime_type="application/json",
                response_schema=response_schema,
            ),
        )
        usage = getattr(response, "usage_metadata", None)
        tok_in = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
        tok_out = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, response_schema):
            return parsed.model_dump_json(), tok_in, tok_out
        raw_text = getattr(response, "text", None) or ""
        return raw_text, tok_in, tok_out

    def _usable_models_locked(self, chain: list[str]) -> list[str]:
        now_mono = self._time()
        now_utc = self._utc_now()
        usable: list[str] = []
        for m in chain:
            if self._is_model_exhausted(m, now_utc):
                continue
            if self._model_cooldown > 0 and (now_mono - self._model_failed_at.get(m, -1e9)) < self._model_cooldown:
                continue
            usable.append(m)
        return usable

    def is_strong_chain_exhausted(self) -> bool:
        """Return True if every model in the strong verification chain is exhausted/cooling down."""
        settings = get_settings()
        strong_chain = build_model_chain(settings.gemini_model_strong, self._fallback_models)
        if not strong_chain:
            return True
        with self._stats_lock:
            self._roll_usage_date_if_needed()
            return len(self._usable_models_locked(strong_chain)) == 0

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
        temperature: float = 0.0,
        bypass_cache: bool = False,
        timeout_ms: int | None = None,
    ) -> LLMResponse[T]:
        """Call Gemini with Pacific-date quota, per-call timeout, fallback chain, and cache."""
        models_to_try = build_model_chain(model, self._fallback_models)
        resolved_timeout = timeout_ms if timeout_ms is not None else self._timeout_ms

        if not bypass_cache:
            for m in models_to_try:
                key = self._cache_key(
                    model=m,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_schema=response_schema,
                )
                cached = self._read_cache(key, response_schema)
                if cached is not None:
                    with self._stats_lock:
                        self._stats.cache_hits += 1
                    return LLMResponse(parsed=cached, model_used=m, from_cache=True)

        with self._stats_lock:
            self._roll_usage_date_if_needed()
            active_models = self._usable_models_locked(models_to_try)
            if not active_models:
                self._stats.circuit_open_events += 1
                self._stats.circuit_is_open = True
                raise LLMUnavailable(
                    "Global circuit open: every model in the chain is exhausted or cooling down."
                )
            self._stats.circuit_is_open = False

        last_err: Exception | None = None
        for idx, candidate_model in enumerate(active_models):
            if idx > 0 or candidate_model != model:
                with self._stats_lock:
                    self._stats.fallbacks_used += 1

            for attempt in range(1, self._max_attempts + 1):
                self._bucket.acquire()
                with self._semaphore:
                    with self._stats_lock:
                        self._roll_usage_date_if_needed()
                        self._stats.calls_made += 1
                        self._stats.calls_by_model[candidate_model] = (
                            self._stats.calls_by_model.get(candidate_model, 0) + 1
                        )
                        self._calls_today[candidate_model] = (
                            self._calls_today.get(candidate_model, 0) + 1
                        )
                        self._save_usage()
                    try:
                        raw_json, tok_in, tok_out = self._invoke_sdk(
                            model=candidate_model,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            response_schema=response_schema,
                            temperature=temperature,
                            timeout_ms=resolved_timeout,
                        )
                        parsed = response_schema.model_validate_json(raw_json)
                        with self._stats_lock:
                            self._stats.tokens_in_by_model[candidate_model] = (
                                self._stats.tokens_in_by_model.get(candidate_model, 0) + tok_in
                            )
                            self._stats.tokens_out_by_model[candidate_model] = (
                                self._stats.tokens_out_by_model.get(candidate_model, 0) + tok_out
                            )
                            self._model_failed_at.pop(candidate_model, None)
                        key = self._cache_key(
                            model=candidate_model,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            response_schema=response_schema,
                        )
                        if not bypass_cache:
                            self._write_cache(key, parsed)
                        return LLMResponse(
                            parsed=parsed,
                            model_used=candidate_model,
                            from_cache=False,
                            tokens_in=tok_in,
                            tokens_out=tok_out,
                        )
                    except LLMUnavailable:
                        raise
                    except Exception as exc:
                        last_err = exc
                        with self._stats_lock:
                            self._stats.failures_by_model[candidate_model] = (
                                self._stats.failures_by_model.get(candidate_model, 0) + 1
                            )
                            self._stats.last_error_by_model[candidate_model] = (
                                f"{type(exc).__name__}: {str(exc)[:180]}"
                            )

                        if _is_429_error(exc):
                            with self._stats_lock:
                                self._stats.rate_limit_429_count += 1
                                self._stats.rate_limit_429_by_model[candidate_model] = (
                                    self._stats.rate_limit_429_by_model.get(candidate_model, 0) + 1
                                )
                            if _is_daily_quota_error(exc):
                                with self._stats_lock:
                                    self._mark_model_exhausted(candidate_model)
                                logger.warning(
                                    "Model %s hit daily quota; marked exhausted and moving to next model.",
                                    candidate_model,
                                )
                                break

                            if attempt < self._max_attempts:
                                with self._stats_lock:
                                    self._stats.retries += 1
                                retry_delay = _extract_retry_delay_seconds(exc)
                                if retry_delay is None:
                                    retry_delay = self._backoff_base * (2 ** (attempt - 1)) + random.uniform(0.0, 0.25)
                                self._sleep(retry_delay)
                                continue
                            with self._stats_lock:
                                self._model_failed_at[candidate_model] = self._time()
                            break

                        if _is_timeout_or_504_error(exc):
                            with self._stats_lock:
                                self._stats.timeout_count += 1
                                self._stats.server_error_count += 1
                            if attempt < self._deadline_retry_attempts:
                                with self._stats_lock:
                                    self._stats.retries += 1
                                if self._backoff_base > 0:
                                    self._sleep(self._backoff_base)
                                continue
                            with self._stats_lock:
                                self._model_failed_at[candidate_model] = self._time()
                            break

                        if _is_server_or_availability_error(exc):
                            with self._stats_lock:
                                self._stats.server_error_count += 1
                            if attempt < self._server_retry_attempts:
                                with self._stats_lock:
                                    self._stats.retries += 1
                                if self._backoff_base > 0:
                                    self._sleep(self._backoff_base * attempt)
                                continue
                            with self._stats_lock:
                                self._model_failed_at[candidate_model] = self._time()
                            break

                        if attempt < self._max_attempts:
                            with self._stats_lock:
                                self._stats.retries += 1
                            continue
                        with self._stats_lock:
                            self._model_failed_at[candidate_model] = self._time()
                        break

        with self._stats_lock:
            remaining = self._usable_models_locked(models_to_try)
            if not remaining:
                self._stats.circuit_open_events += 1
                self._stats.circuit_is_open = True

        raise LLMUnavailable(
            f"All Gemini models in chain failed ({type(last_err).__name__ if last_err else 'unknown'})."
        )

    def get_stats(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of observability counters (no secrets)."""
        settings = get_settings()
        strong_chain = build_model_chain(settings.gemini_model_strong, self._fallback_models)
        fast_chain = build_model_chain(settings.gemini_model_fast, self._fallback_models)
        all_chain = build_model_chain(
            settings.gemini_model_strong,
            [settings.gemini_model_fast, *self._fallback_models],
        )
        budgets_cfg = settings.daily_budget_map()

        with self._stats_lock:
            self._roll_usage_date_if_needed()
            usable = self._usable_models_locked(all_chain)
            if len(usable) == 0 and len(all_chain) > 0:
                self._stats.circuit_is_open = True

            daily_budgets: dict[str, dict[str, int | None]] = {}
            for m in all_chain:
                limit = budgets_cfg.get(m, 0)
                used = self._calls_today.get(m, 0)
                daily_budgets[m] = {
                    "limit": limit if limit > 0 else None,
                    "used": used,
                    "remaining": max(0, limit - used) if limit > 0 else None,
                }

            return {
                "calls_made": self._stats.calls_made,
                "cache_hits": self._stats.cache_hits,
                "rate_limit_429_count": self._stats.rate_limit_429_count,
                "server_error_count": self._stats.server_error_count,
                "timeout_count": self._stats.timeout_count,
                "retries": self._stats.retries,
                "fallbacks_used": self._stats.fallbacks_used,
                "circuit_open_events": self._stats.circuit_open_events,
                "circuit_is_open": self._stats.circuit_is_open,
                "active_chains": {"strong": strong_chain, "fast": fast_chain},
                "usable_models": usable,
                "usage_date_pacific": self._usage_date,
                "calls_today_by_model": dict(self._calls_today),
                "daily_budgets": daily_budgets,
                "exhausted_until_by_model": dict(self._exhausted_until),
                "rate_limit_429_by_model": dict(self._stats.rate_limit_429_by_model),
                "last_error_by_model": dict(self._stats.last_error_by_model),
                "calls_by_model": dict(self._stats.calls_by_model),
                "failures_by_model": dict(self._stats.failures_by_model),
                "tokens_in_by_model": dict(self._stats.tokens_in_by_model),
                "tokens_out_by_model": dict(self._stats.tokens_out_by_model),
            }


class MockLLM:
    """Deterministic in-memory mock LLM for unit tests (never hits network)."""

    def __init__(
        self,
        handler: Callable[[str, str, str, type[BaseModel]], BaseModel] | None = None,
        *,
        model_name: str = "mock-gemini-fast",
    ) -> None:
        self._handler = handler
        self._model_name = model_name
        self.calls: int = 0

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
        temperature: float = 0.0,
        bypass_cache: bool = False,
        timeout_ms: int | None = None,
    ) -> LLMResponse[T]:
        self.calls += 1
        if self._handler is None:
            raise LLMUnavailable("MockLLM configured to simulate unavailability.")
        try:
            out = self._handler(model, system_prompt, user_prompt, response_schema)
            validated = response_schema.model_validate(out.model_dump())
        except Exception as exc:
            raise LLMUnavailable(f"MockLLM error: {type(exc).__name__}: {exc}") from exc
        return LLMResponse(
            parsed=validated,
            model_used=self._model_name,
            from_cache=False,
            tokens_in=10,
            tokens_out=10,
        )

    def get_stats(self) -> dict[str, Any]:
        return {
            "calls_made": self.calls,
            "cache_hits": 0,
            "rate_limit_429_count": 0,
            "server_error_count": 0,
            "timeout_count": 0,
            "retries": 0,
            "fallbacks_used": 0,
            "circuit_open_events": 0,
            "circuit_is_open": False,
            "usable_models": [self._model_name],
        }


@lru_cache
def get_llm_client() -> LLMClient:
    """Return the shared global LLMClient singleton."""
    return LLMClient()
