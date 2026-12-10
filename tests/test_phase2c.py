"""Unit tests for Phase 2c (fallback chain, verify cache, deterministic verifier, honest labels)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema
from app.evidence.store import EvidenceSearchHit, EvidenceStore
from app.llm.client import LLMClient, MockLLM, build_model_chain
from app.pipeline.deterministic_verifier import deterministic_verify_policy_claim


class _SimpleOut(BaseModel):
    ok: bool


def _rbi_dec_hit() -> EvidenceSearchHit:
    return EvidenceSearchHit(
        doc_id="rbi_mpc_2026_12_04",
        passage_id="p1",
        citation="rbi_mpc_2026_12_04:p1",
        text=(
            "The Monetary Policy Committee (MPC) voted unanimously to increase the policy repo rate "
            "by 50 basis points to 6.00 per cent with immediate effect."
        ),
        score=5.0,
        title="RBI Monetary Policy Statement, December 2-4, 2026",
        url="https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116",
        publisher="Reserve Bank of India (rbi.org.in)",
        tier="tier1_official",
        source_type="official_document_excerpt",
        published_at="2026-12-04",
        retrieved_at="2026-12-10T00:00:00Z",
    )


def test_build_model_chain_never_duplicates() -> None:
    """build_model_chain deduplicates while preserving order."""
    chain = build_model_chain(
        "gemini-3.8-flash",
        ["gemini-3.7-flash", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.7-flash"],
    )
    assert chain == ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"]


def test_fallback_chain_moves_past_503_and_records_model(tmp_path: Path) -> None:
    """On 503 ServerError, LLMClient moves to next fallback model and records answering model."""
    def fake_sdk(model: str, **kwargs):
        if model == "gemini-3.8-flash":
            raise RuntimeError("503 Service Unavailable: overloaded")
        return '{"ok": true}', 10, 5

    client = LLMClient(
        rpm=60,
        fallback_models=["gemini-3.7-flash", "gemini-3.5-flash-lite"],
        max_attempts=3,
        server_retry_attempts=1,
        backoff_base_seconds=0.0,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        sdk_caller=fake_sdk,
    )
    resp = client.generate_structured(
        model="gemini-3.8-flash",
        system_prompt="s",
        user_prompt="u",
        response_schema=_SimpleOut,
    )
    assert resp.model_used == "gemini-3.7-flash"
    stats = client.get_stats()
    assert stats["server_error_count"] == 1
    assert stats["fallbacks_used"] == 1
    assert stats["failures_by_model"]["gemini-3.8-flash"] == 1
    assert stats["calls_by_model"]["gemini-3.7-flash"] == 1


def test_verifier_disk_cache_hit_skips_llm(tmp_path: Path) -> None:
    """Repeated verification hits disk cache under data/cache/verify/ without calling LLM."""
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_mpc_2026_12_04:p1",
            sentence_ids=["S1"],
            reason="Confirmed.",
        )
    )
    hit = _rbi_dec_hit()
    v1 = VerifierLLM(llm_client=mock, cache_dir=tmp_path, use_disk_cache=True)
    r1 = v1.verify("RBI hiked repo rate by 50 bps to 6.00%.", [hit])
    assert r1.verdict == "supports"
    assert r1.from_cache is False
    assert mock.calls == 1

    # Fresh VerifierLLM instance pointing at same disk cache dir
    v2 = VerifierLLM(llm_client=mock, cache_dir=tmp_path, use_disk_cache=True)
    r2 = v2.verify("RBI hiked repo rate by 50 bps to 6.00%.", [hit])
    assert r2.verdict == "supports"
    assert r2.from_cache is True
    assert mock.calls == 1


def test_deterministic_verifier_policy_rate_cases() -> None:
    """Task 3: real Dec 2026 hike verifies; hypothetical, wrong level, conditional, wrong institution stay unverified."""
    hits = [_rbi_dec_hit()]

    ok = deterministic_verify_policy_claim(
        "The RBI MPC increased the policy repo rate by 50 basis points to 6.00% on December 4, 2026.",
        hits,
    )
    assert ok.supported is True
    assert ok.citation == "rbi_mpc_2026_12_04:p1"
    assert "6.00 per cent" in ok.supporting_quote

    hyp = deterministic_verify_policy_claim(
        "RBI raises the repo rate by a further 50 basis points to 6.50%.",
        hits,
    )
    assert hyp.supported is False

    wrong_hold = deterministic_verify_policy_claim(
        "RBI left the repo rate unchanged at 6.50% on 4 December 2026.",
        hits,
    )
    assert wrong_hold.supported is False

    cond = deterministic_verify_policy_claim(
        "RBI may raise the policy repo rate by 50 bps to 6.00%.",
        hits,
    )
    assert cond.supported is False

    wrong_inst = deterministic_verify_policy_claim(
        "Federal Reserve increased the policy repo rate by 50 bps to 6.00%.",
        hits,
    )
    assert wrong_inst.supported is False


def test_evidence_source_types_are_honest() -> None:
    """Corporate actions are labeled exchange_corporate_action, never official_document_excerpt."""
    store = EvidenceStore()
    docs = {d.doc_id: d for d in store.list_docs()}
    ca_docs = [d for did, d in docs.items() if did.startswith("nse_ca_")]
    assert len(ca_docs) == 4
    for d in ca_docs:
        assert d.source_type == "exchange_corporate_action"
        assert "filing" not in d.title.lower()
