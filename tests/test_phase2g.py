"""Phase 2g tests: Scenario 1 parity, corporate-action matcher, latency fast-path, model tier."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.agents.screener_llm import QuarantinedScreenerLLM, _LLMClaimList
from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceSearchHit, EvidenceStore
from app.llm.client import LLMUnavailable, MockLLM
from app.pipeline.corporate_action_verifier import deterministic_verify_corporate_action
from app.pipeline.deterministic_verifier import deterministic_verify_policy_claim
from app.pipeline.screener import ScreenerService
from app.pipeline.verifier import ClaimVerifier
from app.schemas.feed import (
    ClaimType,
    ClaimVerdict,
    ExtractedClaim,
    FeedItem,
    IngestChannel,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _build_temp_store(tmp_path: Path) -> EvidenceStore:
    store = EvidenceStore(evidence_dir=tmp_path)
    doc_rbi = EvidenceDoc(
        doc_id="rbi_mpc_2026_12_04",
        title="RBI MPC Resolution 4 December 2026 (Synthetic Test Copy)",
        url="https://www.rbi.org.in/example",
        publisher="Reserve Bank of India",
        tier="tier1_official",
        retrieved_at=_now_iso(),
        published_at="2026-12-04",
        source_type="official_document_excerpt",
    )
    p4_text = (
        "2. After a detailed assessment of the evolving macroeconomic and financial developments "
        "and the outlook, the MPC decided unanimously to increase the policy repo rate under the "
        "liquidity adjustment facility (LAF) by 50 bps to 6.00 per cent with immediate effect. "
        "Consequently, the standing deposit facility (SDF) rate stands adjusted at 5.75 per cent "
        "and the marginal standing facility (MSF) rate and the Bank Rate at 6.25 per cent."
    )
    doc_tcs = EvidenceDoc(
        doc_id="nse_ca_TCS",
        title="NSE Corporate Actions - TCS.NS (Synthetic Test Copy)",
        url="mcp:get_corporate_actions",
        publisher="NSE",
        tier="tier1_official",
        retrieved_at=_now_iso(),
        published_at="2026-10-16",
        ticker="TCS.NS",
        source_type="exchange_corporate_action",
    )
    tcs_text = (
        "TCS.NS corporate action: series EQ, ex-date 2026-10-16, record date 2026-10-16, "
        "subject Interim Dividend - Rs 11 Per Share."
    )
    store.save_bundle(
        doc_rbi,
        [EvidencePassage(doc_id=doc_rbi.doc_id, passage_id="p4", text=p4_text, char_span=(0, len(p4_text)))],
    )
    store.save_bundle(
        doc_tcs,
        [EvidencePassage(doc_id=doc_tcs.doc_id, passage_id="p1", text=tcs_text, char_span=(0, len(tcs_text)))],
    )
    return store


def test_scenario1_parity_across_four_llm_behaviours(tmp_path: Path):
    """Scenario 1 gives identical verdict, bucket, method, citation across 4 mock LLM modes."""
    store = _build_temp_store(tmp_path)
    claim_text = (
        "The RBI Monetary Policy Committee increased the policy repo rate by 50 basis points "
        "to 6.00 per cent on December 4, 2026, with SDF at 5.75 per cent and MSF at 6.25 per cent."
    )
    item = FeedItem(
        id="s1_test",
        title="RBI hikes repo rate",
        text=claim_text,
        source_label="User paste",
        ingest_channel=IngestChannel.judge_feed,
        received_at=_now_iso(),
    )

    def _run_with_llm(llm_client: MockLLM) -> dict:
        ext_llm = QuarantinedScreenerLLM(llm_client=llm_client)
        ver_llm = VerifierLLM(llm_client=llm_client, cache_dir=tmp_path / "vcache")
        verifier = ClaimVerifier(evidence_store=store, verifier_llm=ver_llm)
        svc = ScreenerService(llm_extractor=ext_llm, verifier=verifier)
        audit = svc.screen_batch([item], use_llm=True, verify=True, bypass_cache=True, store=False)
        res = audit.items[0]
        return {
            "usable_claims": [u.claim for u in res.usable_claims],
            "verifications": [
                (
                    v.claim,
                    v.verdict,
                    v.method,
                    v.evidence[0].citation if v.evidence else None,
                )
                for v in res.verifications
            ],
            "unverified": [u.claim for u in res.unverified_claims],
            "excluded": [e.claim for e in res.excluded_claims],
        }

    # 1. Healthy LLM
    def healthy_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        if schema is _LLMClaimList:
            return _LLMClaimList(
                claims=[
                    ExtractedClaim(
                        claim=claim_text,
                        exact_quote=claim_text,
                        claim_type=ClaimType.fact,
                        ticker=None,
                        is_verifiable_event=True,
                        attribution="RBI",
                        urgency_or_hype=False,
                    )
                ]
            )
        return _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_mpc_2026_12_04:p4",
            sentence_ids=["S1", "S2"],
            reason="Matches MPC decision.",
        )

    # 2. Failing LLM
    def failing_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        raise LLMUnavailable("Simulated outage")

    # 3. Garbage LLM
    def garbage_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        raise ValueError("Invalid JSON")

    # 4. Non-verbatim / invalid sentence ID LLM
    def bad_id_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        if schema is _LLMClaimList:
            return _LLMClaimList(
                claims=[
                    ExtractedClaim(
                        claim=claim_text,
                        exact_quote=claim_text,
                        claim_type=ClaimType.fact,
                        ticker=None,
                        is_verifiable_event=True,
                        attribution="RBI",
                        urgency_or_hype=False,
                    )
                ]
            )
        return _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_mpc_2026_12_04:p4",
            sentence_ids=["S99"],
            reason="Bad id.",
        )

    out_healthy = _run_with_llm(MockLLM(healthy_handler, model_name="gemini-3.8-flash"))
    out_failing = _run_with_llm(MockLLM(failing_handler, model_name="gemini-3.8-flash"))
    out_garbage = _run_with_llm(MockLLM(garbage_handler, model_name="gemini-3.8-flash"))
    out_bad_id = _run_with_llm(MockLLM(bad_id_handler, model_name="gemini-3.8-flash"))

    for out in (out_healthy, out_failing, out_garbage, out_bad_id):
        assert len(out["usable_claims"]) == 1
        verified_v = [v for v in out["verifications"] if v[1] == ClaimVerdict.verified]
        assert len(verified_v) == 1
        assert verified_v[0][2] == "deterministic_numeric_match"
        assert verified_v[0][3] == "rbi_mpc_2026_12_04:p4"
        assert out["excluded"] == []


def test_deterministic_policy_wrong_secondary_sdf_stays_unverified(tmp_path: Path):
    """A claim with a wrong secondary SDF value (5.50% instead of 5.75%) must not verify."""
    store = _build_temp_store(tmp_path)
    hits = store.search("RBI repo rate 6.00 SDF 5.50 MSF 6.25", top_k=3)
    res = deterministic_verify_policy_claim(
        "RBI increased the repo rate by 50 bps to 6.00% on December 4, 2026, with SDF at 5.50% and MSF at 6.25%.",
        hits,
    )
    assert not res.supported and not res.contradicted


def test_corporate_action_verifier_parity_and_guards(tmp_path: Path):
    """Corporate-action matcher handles Scenario 4, wrong amount, wrong company, and forward claims."""
    store = _build_temp_store(tmp_path)
    hits = store.search("TCS Interim Dividend Rs 11 2026-10-16", top_k=3)

    # Exact match verifies deterministically
    res_ok = deterministic_verify_corporate_action(
        "TCS announced an interim dividend of Rs 11 per share with ex-date 2026-10-16.",
        hits,
    )
    assert res_ok.supported
    assert res_ok.citation == "nse_ca_TCS:p1"

    # Wrong amount with same ticker, action, and date -> contradicts
    res_wrong_amt = deterministic_verify_corporate_action(
        "TCS announced an interim dividend of Rs 12 per share with ex-date 2026-10-16.",
        hits,
    )
    assert res_wrong_amt.contradicted

    # Different company with same amount -> no_evidence
    res_wrong_co = deterministic_verify_corporate_action(
        "Infosys announced an interim dividend of Rs 11 per share with ex-date 2026-10-16.",
        hits,
    )
    assert not res_wrong_co.supported and not res_wrong_co.contradicted

    # Full verifier pipeline: Scenario 4 uses deterministic_corporate_action regardless of LLM health
    failing_llm = MockLLM(lambda *a: (_ for _ in ()).throw(LLMUnavailable("down")), model_name="gemini-3.8-flash")
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=failing_llm, cache_dir=tmp_path / "vc2"),
    )
    claim = ExtractedClaim(
        claim="TCS declared an interim dividend of Rs 11 per share with ex-date 2026-10-16.",
        exact_quote="TCS declared an interim dividend of Rs 11 per share with ex-date 2026-10-16.",
        claim_type=ClaimType.fact,
        ticker="TCS.NS",
        is_verifiable_event=True,
        urgency_or_hype=False,
    )
    cv = verifier.verify_claims([claim], item_id="tcs_1", bypass_cache=True)[0]
    assert cv.verdict == ClaimVerdict.verified
    assert cv.method == "deterministic_corporate_action"

    # Forward-looking dividend claim -> scenario_candidates, never verified
    fwd_item = FeedItem(
        id="fwd_div",
        title="TCS outlook",
        text="TCS may declare an interim dividend of Rs 11 per share next quarter.",
        source_label="User paste",
        ingest_channel=IngestChannel.judge_feed,
        received_at=_now_iso(),
    )
    svc = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=failing_llm),
        verifier=verifier,
    )
    audit = svc.screen_batch([fwd_item], use_llm=True, verify=True, bypass_cache=True, store=False)
    assert len(audit.items[0].scenario_candidates) == 1
    assert audit.items[0].usable_claims == []


def test_fast_path_temporal_skips_extractor_llm(tmp_path: Path):
    """Forward-looking / incremental claims with no flags skip the extractor LLM."""
    llm_calls = []

    def tracking_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        llm_calls.append(schema.__name__)
        raise AssertionError("Extractor LLM should not be called for fast-path temporal item")

    llm = MockLLM(tracking_handler, model_name="gemini-3.5-flash-lite")
    svc = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=llm),
        verifier=ClaimVerifier(
            evidence_store=_build_temp_store(tmp_path),
            verifier_llm=VerifierLLM(llm_client=llm, cache_dir=tmp_path / "vc3"),
        ),
    )
    item = FeedItem(
        id="hyp_1",
        title="Hypothetical hike",
        text="RBI raises the repo rate by a further 50 basis points to 6.50%.",
        source_label="Judge input",
        ingest_channel=IngestChannel.judge_feed,
        received_at=_now_iso(),
    )
    events: list[tuple[str, str, str]] = []
    audit = svc.screen_batch(
        [item],
        use_llm=True,
        verify=True,
        bypass_cache=True,
        store=False,
        progress_callback=lambda iid, stg, status: events.append((iid, stg, status)),
    )
    assert llm_calls == []
    res = audit.items[0]
    assert len(res.scenario_candidates) == 1
    assert any(s.stage == "extract_llm" and s.status == "skipped_fast_path_temporal" for s in res.stages)
    assert any(e[1] == "extract_llm" and e[2] == "skipped_fast_path_temporal" for e in events)


def test_item_deadline_exceeded_flag(tmp_path: Path):
    """Per-item soft deadline marks item_deadline_exceeded when exceeded."""
    def slow_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        time.sleep(0.05)
        return _LLMClaimList(
            claims=[
                ExtractedClaim(
                    claim="HDFC Bank reported steady deposit growth in Q2.",
                    exact_quote="HDFC Bank reported steady deposit growth in Q2.",
                    claim_type=ClaimType.fact,
                    ticker="HDFCBANK.NS",
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ]
        )

    llm = MockLLM(slow_handler, model_name="gemini-3.5-flash-lite")
    svc = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=llm),
        verifier=ClaimVerifier(
            evidence_store=_build_temp_store(tmp_path),
            verifier_llm=VerifierLLM(llm_client=llm, cache_dir=tmp_path / "vc4"),
        ),
        item_deadline_seconds=0.01,
    )
    item = FeedItem(
        id="slow_item",
        title="HDFC update",
        text="HDFC Bank reported steady deposit growth in Q2.",
        source_label="User",
        ingest_channel=IngestChannel.judge_feed,
        received_at=_now_iso(),
    )
    res = svc.screen_item(item, use_llm=True, verify=True, bypass_cache=True)
    codes = {f.code for f in res.flags}
    assert "item_deadline_exceeded" in codes


def test_verifier_model_tier_visibility(tmp_path: Path):
    """verifier_model_tier marks 'below_strong_fallback' when a non-strong model answers."""
    store = _build_temp_store(tmp_path)

    def _verdict_handler(model: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        return _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_mpc_2026_12_04:p4",
            sentence_ids=["S1"],
            reason="Confirmed.",
        )

    fast_llm = MockLLM(_verdict_handler, model_name="gemini-3.5-flash-lite")
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=fast_llm, cache_dir=tmp_path / "vc5"),
    )
    claim2 = ExtractedClaim(
        claim="The Reserve Bank of India MPC decided unanimously on the policy repo rate.",
        exact_quote="The Reserve Bank of India MPC decided unanimously on the policy repo rate.",
        claim_type=ClaimType.fact,
        ticker=None,
        is_verifiable_event=True,
        urgency_or_hype=False,
    )
    cv = verifier.verify_claims([claim2], item_id="t2", bypass_cache=True)[0]
    assert cv.verifier_model_tier == "below_strong_fallback"
