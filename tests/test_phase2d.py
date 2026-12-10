"""Unit tests for Phase 2d (per-model quota, 3 claim buckets, deterministic conflict, inbox ingestion, coverage)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.screener_llm import QuarantinedScreenerLLM, _LLMClaimList
from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceSearchHit, EvidenceStore
from app.llm.client import LLMClient, LLMUnavailable, MockLLM
from app.main import app
from app.pipeline.deterministic_verifier import deterministic_verify_policy_claim
from app.pipeline.screener import ScreenerService
from app.pipeline.verifier import ClaimVerifier
from app.schemas.feed import ClaimType, ExtractedClaim, FeedItem, IngestChannel, ScreenStatus
from scripts.ingest_evidence_inbox import ingest_inbox


class _Out(BaseModel):
    v: str


def test_per_model_daily_quota_moves_to_next_model_without_opening_global_circuit(tmp_path: Path) -> None:
    """Exhausting model A marks only model A exhausted and moves calls to model B."""
    def fake_sdk(model: str, **kwargs):
        if model == "model-a":
            raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel")
        return '{"v": "from-b"}', 8, 4

    client = LLMClient(
        rpm=60,
        fallback_models=["model-b"],
        max_attempts=2,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        sdk_caller=fake_sdk,
    )
    resp = client.generate_structured(
        model="model-a",
        system_prompt="s",
        user_prompt="u",
        response_schema=_Out,
    )
    assert resp.model_used == "model-b"
    stats = client.get_stats()
    assert stats["circuit_is_open"] is False
    assert "model-a" in stats["exhausted_until_by_model"]
    assert stats["fallbacks_used"] == 1


def test_global_circuit_opens_only_when_all_models_exhausted(tmp_path: Path) -> None:
    """Global circuit opens only when every model in the chain is exhausted."""
    def fake_sdk(model: str, **kwargs):
        raise RuntimeError("429 RESOURCE_EXHAUSTED: daily limit reached")

    client = LLMClient(
        rpm=60,
        fallback_models=["model-b"],
        max_attempts=2,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        sdk_caller=fake_sdk,
    )
    with pytest.raises(LLMUnavailable):
        client.generate_structured(
            model="model-a",
            system_prompt="s",
            user_prompt="u1",
            response_schema=_Out,
        )
    stats = client.get_stats()
    assert stats["circuit_is_open"] is True
    assert "model-a" in stats["exhausted_until_by_model"]
    assert "model-b" in stats["exhausted_until_by_model"]


def test_per_model_usage_persists_and_resets_on_new_date(tmp_path: Path) -> None:
    """calls_today persists to llm_usage.json and resets when UTC date advances."""
    day1 = [datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)]
    usage_file = tmp_path / "llm_usage.json"

    c1 = LLMClient(
        rpm=60,
        fallback_models=[],
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=usage_file,
        utc_now_fn=lambda: day1[0],
        sdk_caller=lambda **kw: ('{"v": "ok"}', 1, 1),
    )
    c1.generate_structured(model="m1", system_prompt="s", user_prompt="u1", response_schema=_Out)
    assert c1.get_stats()["calls_today_by_model"]["m1"] == 1
    assert usage_file.exists()

    # Reload same date -> persisted
    c2 = LLMClient(
        rpm=60,
        fallback_models=[],
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=usage_file,
        utc_now_fn=lambda: day1[0],
        sdk_caller=lambda **kw: ('{"v": "ok"}', 1, 1),
    )
    assert c2.get_stats()["calls_today_by_model"]["m1"] == 1

    # Advance date -> resets
    day1[0] = day1[0] + timedelta(days=1)
    assert c2.get_stats()["calls_today_by_model"] == {}


def test_claim_buckets_and_deterministic_conflict(tmp_path: Path) -> None:
    """Contradicted policy hold goes to excluded_claims; hypothetical goes to scenario_candidates; past fact without evidence goes to unverified_claims."""
    store = EvidenceStore(evidence_dir=tmp_path / "ev")
    store.save_bundle(
        EvidenceDoc(
            doc_id="rbi_dec",
            title="RBI Monetary Policy Statement, December 2-4, 2026",
            url="https://www.rbi.org.in/dec",
            publisher="Reserve Bank of India",
            tier="tier1_official",
            retrieved_at="2026-12-10T00:00:00Z",
            published_at="2026-12-04",
        ),
        [
            EvidencePassage(
                doc_id="rbi_dec",
                passage_id="p1",
                text="The MPC voted unanimously to increase the policy repo rate by 50 basis points to 6.00 per cent.",
                char_span=(0, 96),
            )
        ],
    )

    failing_llm = MockLLM(handler=None)
    screener = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=failing_llm),
        verifier=ClaimVerifier(
            evidence_store=store,
            verifier_llm=VerifierLLM(llm_client=failing_llm, use_disk_cache=False),
        ),
    )

    # 1. Contradicted hold at 6.50% -> deterministic_numeric_conflict -> excluded_claims
    contra_res = screener.screen_item(
        FeedItem(
            id="s6",
            title="Hold",
            text="RBI left the repo rate unchanged at 6.50% on 4 December 2026.",
            source_label="user_note",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        ),
        verify=True,
    )
    assert contra_res.status == ScreenStatus.rejected
    assert contra_res.scenario_candidates == []
    assert any("deterministic_numeric_conflict" in e.reason for e in contra_res.excluded_claims)

    # 2. Hypothetical further +50 bps -> scenario_candidates
    hyp_res = screener.screen_item(
        FeedItem(
            id="s2",
            title="What-if",
            text="RBI raises the repo rate by a further 50 basis points next quarter.",
            source_label="user_note",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        ),
        verify=True,
    )
    assert len(hyp_res.scenario_candidates) >= 1
    assert hyp_res.scenario_candidates[0].label == "SCENARIO — what-if only, not used in base thesis"
    assert hyp_res.usable_claims == []

    # 3. Past-dated TCS dividend claim without evidence -> unverified_claims (never scenario_candidates)
    past_res = screener.screen_item(
        FeedItem(
            id="s4",
            title="Dividend",
            text="TCS announced an interim dividend of Rs 11 per share in January 2026.",
            source_label="user_note",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        ),
        verify=True,
    )
    assert past_res.scenario_candidates == []
    assert len(past_res.unverified_claims) >= 1
    assert past_res.unverified_claims[0].reason in ("no supporting evidence found", "verifier unavailable")


def test_tier3_vendor_alone_cannot_verify(tmp_path: Path) -> None:
    """tier3_vendor evidence alone never produces ClaimVerdict.verified."""
    store = EvidenceStore(evidence_dir=tmp_path / "ev")
    store.save_bundle(
        EvidenceDoc(
            doc_id="vendor_yfinance_tcs",
            title="Vendor Fundamentals — TCS.NS",
            url="https://finance.yahoo.com/quote/TCS.NS",
            publisher="Yahoo Finance via yfinance (unofficial)",
            tier="tier3_vendor",
            retrieved_at="2026-12-10T00:00:00Z",
            published_at="2026-12-10",
            ticker="TCS.NS",
            source_type="vendor_fundamental_data",
        ),
        [
            EvidencePassage(
                doc_id="vendor_yfinance_tcs",
                passage_id="trailingPE",
                text="TCS.NS Trailing P/E ratio: 25.4 (Yahoo Finance via yfinance, unofficial).",
                char_span=(0, 74),
            )
        ],
    )
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="vendor_yfinance_tcs:trailingPE",
            sentence_ids=["S1"],
            reason="Matches vendor metric.",
        )
    )
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=mock, use_disk_cache=False),
    )
    res = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="TCS.NS trailing P/E ratio is 25.4.",
                exact_quote="TCS.NS trailing P/E ratio is 25.4.",
                claim_type=ClaimType.fact,
                ticker="TCS.NS",
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="v3",
    )
    assert res[0].verdict.value == "unverified"


def test_inbox_ingestion_idempotent_and_coverage_endpoint(tmp_path: Path) -> None:
    """Ingesting a .txt results file is idempotent and GET /api/evidence/coverage responds cleanly."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    sample = inbox / "TCS.NS__results_press_release__2026-10-09.txt"
    sample.write_text(
        "TCS reported Q2 FY27 revenue of Rs 73,188 crore, up 11.2% year-on-year. "
        "Operating margin stood at 24.0% with net profit at Rs 13,884 crore.",
        encoding="utf-8",
    )
    store = EvidenceStore(evidence_dir=tmp_path / "ev")
    s1 = ingest_inbox(inbox_dir=inbox, store=store)
    s2 = ingest_inbox(inbox_dir=inbox, store=store)
    assert len(s1["files_processed"]) == 1
    assert len(s2["files_processed"]) == 1
    bundles = store.list_bundles()
    assert len(bundles) == 1
    assert bundles[0].doc.tier == "tier1_official"
    assert bundles[0].doc.source_type == "company_results_excerpt"
    assert bundles[0].passages[0].page == 1

    cov_resp = TestClient(app).get("/api/evidence/coverage")
    assert cov_resp.status_code == 200
    assert "RELIANCE.NS" in cov_resp.json()["tickers"]
