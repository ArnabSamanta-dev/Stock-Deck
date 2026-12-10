"""Unit tests for Phase 2e (deterministic-first, S# verbatim-by-construction, deadlines, Pacific quota)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.agents.screener_llm import QuarantinedScreenerLLM, _LLMClaimList
from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceSearchHit, EvidenceStore
from app.llm.client import LLMClient, MockLLM
from app.pipeline.deterministic_verifier import deterministic_verify_policy_claim
from app.pipeline.screener import ScreenerService
from app.pipeline.verifier import ClaimVerifier
from app.schemas.feed import ClaimType, ClaimVerdict, ExtractedClaim, FeedItem, IngestChannel


def _rbi_store(tmp_path: Path) -> EvidenceStore:
    store = EvidenceStore(evidence_dir=tmp_path / "ev")
    store.save_bundle(
        EvidenceDoc(
            doc_id="rbi_mpc_2026_12_04",
            title="RBI Monetary Policy Statement, December 2-4, 2026",
            url="https://www.rbi.org.in/dec",
            publisher="Reserve Bank of India",
            tier="tier1_official",
            retrieved_at="2026-12-10T00:00:00Z",
            published_at="2026-12-04",
        ),
        [
            EvidencePassage(
                doc_id="rbi_mpc_2026_12_04",
                passage_id="p1",
                text=(
                    "The Monetary Policy Committee (MPC) voted unanimously to increase the policy "
                    "repo rate by 50 basis points to 6.00 per cent with immediate effect. "
                    "Consequently, the standing deposit facility (SDF) rate stands adjusted to 5.75 per cent."
                ),
                char_span=(0, 196),
            )
        ],
    )
    return store


def test_deterministic_verifier_variants_and_hindi(tmp_path: Path) -> None:
    """Defect 1: broadened variants ('6%', '6.0%', '0.50%', 'half a percentage point', Hindi) verify."""
    store = _rbi_store(tmp_path)
    hits = store.search("RBI repo rate 6.00", top_k=3)

    variants = [
        "RBI raised the repo rate to 6% on December 4, 2026.",
        "Reserve Bank of India hiked repo rate by 50 bps to 6.0%.",
        "The central bank lifted the repo rate by 0.50% to 6.00 per cent.",
        "MPC increased repo rate by half a percentage point to 6 per cent.",
        "आरबीआई ने दिसंबर 2026 में रेपो दर 50 आधार अंक बढ़ाई और यह 6 प्रतिशत हो गई।",
    ]
    for v in variants:
        res = deterministic_verify_policy_claim(v, hits)
        assert res.supported is True, f"Expected supported for: {v} ({res.reason})"


def test_consistency_scenarios_1_2_6_across_llm_behaviors(tmp_path: Path) -> None:
    """Defect 1: scenarios 1, 2, 6 give identical verdicts whether LLM is down, garbage, or non-verbatim."""
    store = _rbi_store(tmp_path)

    llm_modes = [
        MockLLM(handler=None),  # (a) down
        MockLLM(handler=lambda m, s, u, sch: (_ for _ in ()).throw(ValueError("garbage"))),  # (b) garbage
        MockLLM(
            handler=lambda m, s, u, sch: (
                _LLMClaimList(
                    claims=[
                        ExtractedClaim(
                            claim="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
                            exact_quote="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
                            claim_type=ClaimType.fact,
                            is_verifiable_event=True,
                            urgency_or_hype=False,
                        )
                    ]
                )
                if sch is _LLMClaimList
                else _LLMVerdictSchema(
                    verdict="supports",
                    passage_ref="rbi_mpc_2026_12_04:p1",
                    sentence_ids=["S99"],  # invalid / non-verbatim
                    reason="bad",
                )
            )
        ),  # (c) invalid sentence id
    ]

    results_per_mode = []
    for mock in llm_modes:
        verifier = ClaimVerifier(
            evidence_store=store,
            verifier_llm=VerifierLLM(llm_client=mock, use_disk_cache=False),
        )
        v1 = verifier.verify_claims(
            [
                ExtractedClaim(
                    claim="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
                    exact_quote="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
                    claim_type=ClaimType.fact,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ],
            item_id="s1",
        )[0].verdict
        v2 = verifier.verify_claims(
            [
                ExtractedClaim(
                    claim="RBI raises the repo rate by a further 50 basis points next quarter.",
                    exact_quote="RBI raises the repo rate by a further 50 basis points next quarter.",
                    claim_type=ClaimType.forecast,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ],
            item_id="s2",
        )[0].verdict
        v6 = verifier.verify_claims(
            [
                ExtractedClaim(
                    claim="RBI left the repo rate unchanged at 6.50% on 4 December 2026.",
                    exact_quote="RBI left the repo rate unchanged at 6.50% on 4 December 2026.",
                    claim_type=ClaimType.fact,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ],
            item_id="s6",
        )[0].verdict
        results_per_mode.append((v1, v2, v6))

    for trio in results_per_mode:
        assert trio == (ClaimVerdict.verified, ClaimVerdict.unverified, ClaimVerdict.contradicted)


def test_verbatim_by_construction_sentence_ids_and_entailment_sanity(tmp_path: Path) -> None:
    """Defect 2: valid sentence_ids build exact quote; invalid id downgraded; contradicts sanity check."""
    hit = EvidenceSearchHit(
        doc_id="rbi_mpc_2026_12_04",
        passage_id="p1",
        citation="rbi_mpc_2026_12_04:p1",
        text="Sentence one about growth. Sentence two about 6.00 per cent repo rate.",
        score=5.0,
        title="RBI",
        url="https://www.rbi.org.in/dec",
        publisher="RBI",
        tier="tier1_official",
        source_type="official_document_excerpt",
        published_at="2026-12-04",
        retrieved_at="2026-12-10T00:00:00Z",
    )

    # Valid S2 -> exact sentence built
    m_ok = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports", passage_ref="rbi_mpc_2026_12_04:p1", sentence_ids=["S2"], reason="Matches S2."
        )
    )
    r_ok = VerifierLLM(llm_client=m_ok, use_disk_cache=False).verify("Repo rate at 6.00%", [hit])
    assert r_ok.verdict == "supports"
    assert r_ok.supporting_quote == "Sentence two about 6.00 per cent repo rate."

    # Invalid S9 -> downgraded
    m_bad = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports", passage_ref="rbi_mpc_2026_12_04:p1", sentence_ids=["S9"], reason="Bad id."
        )
    )
    r_bad = VerifierLLM(llm_client=m_bad, use_disk_cache=False).verify("Repo rate at 6.00%", [hit])
    assert r_bad.verdict == "no_evidence"
    assert r_bad.fabricated_quote is True

    # Entailment sanity: contradicting claim -> contradicts with exact S2
    m_con = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="contradicts", passage_ref="rbi_mpc_2026_12_04:p1", sentence_ids=["S2"], reason="S2 shows 6.00%, not 4.00%."
        )
    )
    r_con = VerifierLLM(llm_client=m_con, use_disk_cache=False).verify("Repo rate cut to 4.00%", [hit])
    assert r_con.verdict == "contradicts"
    assert r_con.supporting_quote == "Sentence two about 6.00 per cent repo rate."


def test_stage_deadline_exceeded_flags_item_without_blocking(tmp_path: Path) -> None:
    """Defect 3: expired stage deadline skips LLM and marks item with stage_deadline_exceeded."""
    screener = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=MockLLM(handler=lambda *a: _LLMClaimList(claims=[]))),
        screen_deadline_seconds=0.0,
    )
    res = screener.screen_item(
        FeedItem(
            id="dl-1",
            title="Test",
            text="HDFC Bank reported steady deposit growth in Q2.",
            source_label="user_note",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        )
    )
    assert any(f.code == "stage_deadline_exceeded" for f in res.flags)


def test_pacific_date_counter_and_504_max_one_retry(tmp_path: Path) -> None:
    """Defect 3 & 4: Pacific-date key for usage and 504 retries at most once before moving down chain."""
    class _O(BaseModel):
        v: str

    # 2026-12-10T03:00:00Z is 2026-12-09T19:00:00-08:00 in Pacific Time!
    utc_dt = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)
    calls_per_model: dict[str, int] = {}

    def fake_sdk(model: str, **kwargs):
        calls_per_model[model] = calls_per_model.get(model, 0) + 1
        if model == "m-primary":
            raise RuntimeError("504 DEADLINE_EXCEEDED")
        return '{"v": "ok"}', 5, 2

    client = LLMClient(
        rpm=60,
        fallback_models=["m-backup"],
        max_attempts=3,
        deadline_retry_attempts=2,
        backoff_base_seconds=0.0,
        use_disk_cache=False,
        cache_dir=tmp_path,
        usage_path=tmp_path / "usage.json",
        utc_now_fn=lambda: utc_dt,
        sdk_caller=fake_sdk,
    )
    resp = client.generate_structured(
        model="m-primary",
        system_prompt="s",
        user_prompt="u",
        response_schema=_O,
    )
    assert resp.model_used == "m-backup"
    assert calls_per_model["m-primary"] == 2  # initial + 1 retry max on 504
    stats = client.get_stats()
    assert stats["usage_date_pacific"] == "2026-12-09"
    assert stats["timeout_count"] == 2
