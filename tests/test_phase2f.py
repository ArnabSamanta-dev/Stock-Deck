"""Unit tests for Phase 2f (temporal classifier, tolerant sentence IDs, entailment guard, tie-break)."""

from __future__ import annotations

from pathlib import Path

from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema, normalize_sentence_ids
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceSearchHit, EvidenceStore
from app.llm.client import MockLLM
from app.pipeline.deterministic_verifier import deterministic_verify_policy_claim
from app.pipeline.screener import ScreenerService
from app.pipeline.temporal import TemporalTag, classify_temporal
from app.pipeline.verifier import ClaimVerifier, check_entailment_guard
from app.schemas.feed import ClaimType, ClaimVerdict, ExtractedClaim, FeedItem, IngestChannel


def _store_with_rbi_and_tcs(tmp_path: Path) -> EvidenceStore:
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
                text="The Monetary Policy Committee (MPC) voted unanimously to increase the policy repo rate by 50 basis points to 6.00 per cent.",
                char_span=(0, 121),
            ),
            EvidencePassage(
                doc_id="rbi_mpc_2026_12_04",
                passage_id="p2",
                text="The policy repo rate was increased by 50 basis points to 6.00 per cent on December 4, 2026.",
                char_span=(0, 89),
            ),
        ],
    )
    store.save_bundle(
        EvidenceDoc(
            doc_id="nse_ca_tcs_2026",
            title="NSE Corporate Actions 2026 — TCS",
            url="https://mcp.nseindia.in/bhavcopy/cm/mcp",
            publisher="NSE",
            tier="tier1_official",
            retrieved_at="2026-12-10T00:00:00Z",
            published_at="2026-01-16",
            ticker="TCS.NS",
            source_type="exchange_corporate_action",
        ),
        [
            EvidencePassage(
                doc_id="nse_ca_tcs_2026",
                passage_id="p1",
                text="NSE Corporate Action for TCS (TCS.NS): DIVIDEND on ex-date 2026-01-16, purpose: Interim Dividend Rs 11 Per Share/ Special Dividend Rs 46 Per Share (adjustmentFactor=1.0).",
                char_span=(0, 168),
            )
        ],
    )
    store.save_bundle(
        EvidenceDoc(
            doc_id="vendor_yfinance_reliance",
            title="Vendor Fundamentals — RELIANCE.NS",
            url="https://finance.yahoo.com/quote/RELIANCE.NS",
            publisher="Yahoo Finance via yfinance (unofficial)",
            tier="tier3_vendor",
            retrieved_at="2026-12-10T00:00:00Z",
            published_at="2026-12-10",
            ticker="RELIANCE.NS",
            source_type="vendor_fundamental_data",
        ),
        [
            EvidencePassage(
                doc_id="vendor_yfinance_reliance",
                passage_id="trailingPE",
                text="RELIANCE.NS Trailing P/E ratio: 22.03 (Yahoo Finance via yfinance, unofficial).",
                char_span=(0, 79),
            )
        ],
    )
    return store


def test_temporal_classifier_and_adversarial_contradict_mock(tmp_path: Path) -> None:
    """Defect 1: forward/incremental claims go to scenario_candidates even if LLM always says contradicts."""
    assert classify_temporal("RBI may raise rates in February") == TemporalTag.forward_looking
    assert classify_temporal("RBI raises the repo rate by a further 50 basis points to 6.50%") == TemporalTag.incremental_hypothetical
    assert classify_temporal("आरबीआई रेपो दर में एक और 50 आधार अंक की बढ़ोतरी करता है") == TemporalTag.incremental_hypothetical
    assert classify_temporal("The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.") == TemporalTag.past_or_current_fact

    store = _store_with_rbi_and_tcs(tmp_path)
    always_contradict = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="contradicts",
            passage_ref="rbi_mpc_2026_12_04:p1",
            sentence_ids=["S1"],
            reason="6.50% differs from 6.00%.",
        )
    )
    failing_mock = MockLLM(handler=None)
    garbage_mock = MockLLM(handler=lambda *a: (_ for _ in ()).throw(ValueError("garbage")))

    for mock in (always_contradict, failing_mock, garbage_mock):
        verifier = ClaimVerifier(
            evidence_store=store,
            verifier_llm=VerifierLLM(llm_client=mock, use_disk_cache=False),
        )
        # Scenario 2: further +50 bps -> unverified (temporal_guard) -> scenario_candidates
        s2_ver = verifier.verify_claims(
            [
                ExtractedClaim(
                    claim="RBI raises the repo rate by a further 50 basis points to 6.50%.",
                    exact_quote="RBI raises the repo rate by a further 50 basis points to 6.50%.",
                    claim_type=ClaimType.fact,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ],
            item_id="s2",
        )
        assert s2_ver[0].verdict == ClaimVerdict.unverified
        assert s2_ver[0].method == "temporal_guard"

        # Scenario 1: real Dec 2026 hike -> verified
        s1_ver = verifier.verify_claims(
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
        )
        assert s1_ver[0].verdict == ClaimVerdict.verified

        # Scenario 6: past-dated hold at 6.50% -> contradicted
        s6_ver = verifier.verify_claims(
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
        )
        assert s6_ver[0].verdict == ClaimVerdict.contradicted


def test_tolerant_sentence_id_normalization_and_retry(tmp_path: Path) -> None:
    """Defect 2: 'S1', 's1', '1', '<ref>:S1', '<ref>:p1:S1' accepted; mismatched ref rejected; invalid triggers 1 retry."""
    valid = {"S1", "S2"}
    assert normalize_sentence_ids(["S1"], "nse_ca_tcs_2026:p1", valid) == (["S1"], True)
    assert normalize_sentence_ids(["s2"], "nse_ca_tcs_2026:p1", valid) == (["S2"], True)
    assert normalize_sentence_ids(["1"], "nse_ca_tcs_2026:p1", valid) == (["S1"], True)
    assert normalize_sentence_ids(["nse_ca_tcs_2026:p1:S1"], "nse_ca_tcs_2026:p1", valid) == (["S1"], True)
    assert normalize_sentence_ids(["nse_ca_tcs_2026:p1:p1:S1"], "nse_ca_tcs_2026:p1", valid) == (["S1"], True)
    # Mismatched ref
    assert normalize_sentence_ids(["other_doc:p1:S1"], "nse_ca_tcs_2026:p1", valid) == ([], False)

    # Retry once on invalid id, then succeed
    hit = EvidenceSearchHit(
        doc_id="d1", passage_id="p1", citation="d1:p1",
        text="First sentence. Second sentence.", score=1.0,
        title="Doc", url="https://example.com", publisher="RBI",
        tier="tier1_official", published_at="2026-12-04", retrieved_at="2026-12-10T00:00:00Z",
    )
    calls = [0]

    def handler(m, s, u, sch):
        calls[0] += 1
        if calls[0] == 1:
            return _LLMVerdictSchema(verdict="supports", passage_ref="d1:p1", sentence_ids=["S99"], reason="bad")
        return _LLMVerdictSchema(verdict="supports", passage_ref="d1:p1", sentence_ids=["S1"], reason="fixed")

    res = VerifierLLM(llm_client=MockLLM(handler=handler), use_disk_cache=False).verify("First sentence", [hit])
    assert calls[0] == 2
    assert res.verdict == "supports"
    assert res.supporting_quote == "First sentence."


def test_entailment_guard_wrong_amount_and_wrong_entity(tmp_path: Path) -> None:
    """Defect 3: wrong dividend amount or wrong entity is downgraded with claim_value_not_in_evidence."""
    store = _store_with_rbi_and_tcs(tmp_path)
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports", passage_ref="nse_ca_tcs_2026:p1", sentence_ids=["S1"], reason="Dividend match."
        )
    )
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=mock, use_disk_cache=False),
    )

    # Wrong amount (Rs 99 instead of Rs 11) -> downgraded
    bad_amt = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="TCS announced an interim dividend of INR 99 per share on January 16, 2026.",
                exact_quote="TCS announced an interim dividend of INR 99 per share on January 16, 2026.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="e1",
    )
    assert bad_amt[0].verdict in (ClaimVerdict.unverified, ClaimVerdict.contradicted)
    assert (
        any("claim_value_not_in_evidence" in r for r in bad_amt[0].reasons)
        or bad_amt[0].method == "deterministic_corporate_action"
    )

    # Correct amount (INR 11 == Rs 11, January 16, 2026 == 2026-01-16) -> verified
    good_amt = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="TCS announced an interim dividend of INR 11 per share on January 16, 2026.",
                exact_quote="TCS announced an interim dividend of INR 11 per share on January 16, 2026.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="e2",
    )
    assert good_amt[0].verdict == ClaimVerdict.verified
    assert good_amt[0].entailment_guard == "passed"

    # Wrong company entity (RELIANCE vs TCS passage) -> downgraded
    tcs_hit = store.search("TCS dividend", top_k=1)[0]
    ok, msg = check_entailment_guard("RELIANCE announced an interim dividend of Rs 11.", tcs_hit.text, tcs_hit)
    assert ok is False
    assert "claim_value_not_in_evidence" in msg


def test_passage_tie_break_consistent_live_vs_forced_failure(tmp_path: Path) -> None:
    """Defect 5: deterministic tie-break selects the exact same passage in live and forced-failure modes."""
    store = _store_with_rbi_and_tcs(tmp_path)
    claim = ExtractedClaim(
        claim="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
        exact_quote="The RBI MPC increased the policy repo rate by 50 bps to 6.00% on December 4, 2026.",
        claim_type=ClaimType.fact,
        is_verifiable_event=True,
        urgency_or_hype=False,
    )

    v_live = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=MockLLM(handler=lambda *a: _LLMVerdictSchema(verdict="no_evidence", reason="n/a")), use_disk_cache=False),
    ).verify_claims([claim], item_id="l1")
    v_fail = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=MockLLM(handler=None), use_disk_cache=False),
    ).verify_claims([claim], item_id="f1")

    assert v_live[0].evidence[0].citation == v_fail[0].evidence[0].citation
