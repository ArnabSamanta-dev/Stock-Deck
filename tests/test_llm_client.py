"""Unit tests for the central LLMClient (rate limiter, 429 retry delay, circuit breaker, fallback, cache)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel

from app.llm.client import LLMClient, LLMUnavailable


class _DummyOut(BaseModel):
    answer: str


def test_rate_limiter_and_429_retry_delay_honored(tmp_path: Path) -> None:
    """Rate limiter spaces calls and 429 retryDelay is honored via sleep_fn."""
    sleeps: list[float] = []
    now = [100.0]

    def fake_time() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        now[0] += sec

    attempts = [0]

    def fake_sdk(**kwargs):
        attempts[0] += 1
        if attempts[0] == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: Please retry in 7.5s")
        return '{"answer": "ok"}', 12, 4

    client = LLMClient(
        rpm=60,
        max_concurrency=2,
        fallback_models=[],
        max_attempts=3,
        circuit_cooldown_seconds=60.0,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        use_disk_cache=False,
        time_fn=fake_time,
        sleep_fn=fake_sleep,
        sdk_caller=fake_sdk,
    )

    resp = client.generate_structured(
        model="fast-m",
        system_prompt="sys",
        user_prompt="usr",
        response_schema=_DummyOut,
    )
    assert resp.parsed.answer == "ok"
    assert any(abs(s - 7.5) < 1e-6 for s in sleeps)
    stats = client.get_stats()
    assert stats["rate_limit_429_count"] == 1
    assert stats["retries"] == 1
    assert stats["calls_made"] == 2


def test_daily_quota_opens_circuit_and_fails_fast(tmp_path: Path) -> None:
    """Daily-quota 429 opens circuit breaker and subsequent calls fail fast without SDK."""
    calls = [0]

    def fake_sdk(**kwargs):
        calls[0] += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel exceeded")

    client = LLMClient(
        rpm=60,
        fallback_models=["fallback-m"],
        max_attempts=3,
        circuit_cooldown_seconds=300.0,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        sdk_caller=fake_sdk,
    )

    with pytest.raises(LLMUnavailable):
        client.generate_structured(
            model="fast-m",
            system_prompt="s",
            user_prompt="u1",
            response_schema=_DummyOut,
        )
    assert calls[0] == 2

    # Second call must fail fast without calling SDK
    with pytest.raises(LLMUnavailable, match="Global circuit open"):
        client.generate_structured(
            model="fast-m",
            system_prompt="s",
            user_prompt="u2",
            response_schema=_DummyOut,
        )
    assert calls[0] == 2
    stats = client.get_stats()
    assert stats["circuit_open_events"] >= 1
    assert stats["circuit_is_open"] is True


def test_model_fallback_chain_records_answering_model(tmp_path: Path) -> None:
    """When primary model returns 404/503, fallback model answers and is recorded."""
    def fake_sdk(model: str, **kwargs):
        if model == "primary-m":
            raise RuntimeError("404 model not found")
        return '{"answer": "from-fallback"}', 20, 5

    client = LLMClient(
        rpm=60,
        fallback_models=["backup-m"],
        max_attempts=1,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        sdk_caller=fake_sdk,
    )
    resp = client.generate_structured(
        model="primary-m",
        system_prompt="s",
        user_prompt="u",
        response_schema=_DummyOut,
    )
    assert resp.model_used == "backup-m"
    assert resp.parsed.answer == "from-fallback"
    stats = client.get_stats()
    assert stats["fallbacks_used"] == 1
    assert stats["tokens_in_by_model"]["backup-m"] == 20


def test_cache_hit_does_not_call_llm_or_consume_rate_limit(tmp_path: Path) -> None:
    """Identical prompt hits cache without invoking SDK or consuming token bucket."""
    calls = [0]

    def fake_sdk(**kwargs):
        calls[0] += 1
        return '{"answer": "cached-val"}', 5, 3

    sleeps: list[float] = []
    client = LLMClient(
        rpm=1,  # 1 RPM: a second live call would sleep ~60s!
        fallback_models=[],
        max_attempts=1,
        cache_dir=tmp_path,
        use_disk_cache=True,
        sleep_fn=lambda s: sleeps.append(s),
        sdk_caller=fake_sdk,
    )

    r1 = client.generate_structured(
        model="fast-m",
        system_prompt="s",
        user_prompt="same",
        response_schema=_DummyOut,
    )
    r2 = client.generate_structured(
        model="fast-m",
        system_prompt="s",
        user_prompt="same",
        response_schema=_DummyOut,
    )
    assert r1.from_cache is False
    assert r2.from_cache is True
    assert r2.parsed.answer == "cached-val"
    assert calls[0] == 1
    assert sleeps == []
    assert client.get_stats()["cache_hits"] == 1
