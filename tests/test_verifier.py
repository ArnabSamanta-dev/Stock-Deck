"""Unit tests for Phase 2b (evidence store, verifier, coordination, scenario mode; mock LLM)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.agents.screener_llm import QuarantinedScreenerLLM, _LLMClaimList
from app.agents.verifier_llm import VerifierLLM, _LLMVerdictSchema
from app.data.providers.cache_provider import CacheProvider
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceStore
from app.llm.client import MockLLM
from app.pipeline.coordination import detect_coordination
from app.pipeline.screener import ScreenerService
from app.pipeline.verifier import ClaimVerifier, _publisher_domain
from app.schemas.feed import (
    ClaimType,
    ClaimVerdict,
    ExtractedClaim,
    FeedItem,
    IngestChannel,
    ScreenStatus,
)


def _make_store(tmp_path: Path) -> EvidenceStore:
    store = EvidenceStore(evidence_dir=tmp_path / "ev")
    doc1 = EvidenceDoc(
        doc_id="rbi_test_doc",
        title="RBI Policy Test",
        url="https://www.rbi.org.in/test",
        publisher="Reserve Bank of India",
        tier="tier1_official",
        retrieved_at="2026-12-10T00:00:00Z",
        published_at="2026-12-04",
    )
    p1 = EvidencePassage(
        doc_id="rbi_test_doc",
        passage_id="p1",
        text="The MPC increased the policy repo rate to 6.00 per cent on December 4, 2026.",
        char_span=(0, 75),
    )
    store.save_bundle(doc1, [p1])

    doc2 = EvidenceDoc(
        doc_id="wire_a",
        title="Wire A",
        url="https://reuters.example/1",
        publisher="Reuters",
        tier="tier2_wire",
        retrieved_at="2026-12-10T00:00:00Z",
        published_at="2026-12-04",
    )
    p2 = EvidencePassage(
        doc_id="wire_a",
        passage_id="p1",
        text="HDFC Bank reported 12% deposit growth in Q2.",
        char_span=(0, 44),
    )
    store.save_bundle(doc2, [p2])
    return store


def test_evidence_store_retrieves_rbi_passage_for_rate_hike() -> None:
    """Seeded EvidenceStore returns an RBI passage for a rate-hike query."""
    store = EvidenceStore()
    hits = store.search("RBI repo rate increase 6.00 per cent December 2026", top_k=3)
    assert len(hits) >= 1
    assert any("rbi_mpc_2026" in h.doc_id for h in hits)


def test_fabricated_evidence_quote_is_downgraded(tmp_path: Path) -> None:
    """If verifier LLM cites a non-verbatim quote, it is downgraded to no_evidence."""
    store = _make_store(tmp_path)
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_test_doc:p1",
            sentence_ids=["S99"],  # Invalid sentence ID
            reason="Fake quote",
        )
    )
    verifier = ClaimVerifier(evidence_store=store, verifier_llm=VerifierLLM(llm_client=mock, use_disk_cache=False))
    res = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="HDFC Bank expanded rural branches by 10%.",
                exact_quote="HDFC Bank expanded rural branches by 10%.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="it1",
    )
    assert res[0].verdict == ClaimVerdict.unverified
    assert any("fabricated_evidence_quote" in r for r in res[0].reasons)


def test_tier1_verifies_single_tier2_does_not(tmp_path: Path) -> None:
    """One tier1_official passage verifies; a single tier2_wire publisher does not."""
    store = _make_store(tmp_path)

    # Case A: tier1_official supports
    mock_t1 = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_test_doc:p1",
            sentence_ids=["S1"],
            reason="Confirmed by RBI.",
        )
    )
    v1 = ClaimVerifier(evidence_store=store, verifier_llm=VerifierLLM(llm_client=mock_t1, use_disk_cache=False))
    r1 = v1.verify_claims(
        [
            ExtractedClaim(
                claim="MPC increased repo rate to 6.00 per cent.",
                exact_quote="MPC increased repo rate to 6.00 per cent.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="t1",
    )
    assert r1[0].verdict == ClaimVerdict.verified

    # Case B: single tier2_wire supports -> stays unverified
    mock_t2 = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="wire_a:p1",
            sentence_ids=["S1"],
            reason="Single wire report.",
        )
    )
    v2 = ClaimVerifier(evidence_store=store, verifier_llm=VerifierLLM(llm_client=mock_t2))
    r2 = v2.verify_claims(
        [
            ExtractedClaim(
                claim="HDFC Bank reported 12% deposit growth in Q2.",
                exact_quote="HDFC Bank reported 12% deposit growth in Q2.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="t2",
    )
    assert r2[0].verdict == ClaimVerdict.unverified
    assert _publisher_domain("Reuters (India)") == "reuters"


def test_contradicted_evidence_rejects_claim(tmp_path: Path) -> None:
    """Contradicted claim is excluded and marks item rejected."""
    store = _make_store(tmp_path)
    ext_mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMClaimList(
            claims=[
                ExtractedClaim(
                    claim="RBI cut repo rate to 4.00% on December 4, 2026.",
                    exact_quote="RBI cut repo rate to 4.00% on December 4, 2026.",
                    claim_type=ClaimType.fact,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ]
        )
    )
    ver_mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="contradicts",
            passage_ref="rbi_test_doc:p1",
            sentence_ids=["S1"],
            reason="RBI increased the rate to 6.00%, contradicting the 4.00% cut claim.",
        )
    )
    screener = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=ext_mock),
        verifier=ClaimVerifier(evidence_store=store, verifier_llm=VerifierLLM(llm_client=ver_mock)),
    )
    res = screener.screen_item(
        FeedItem(
            id="contra-1",
            title="Fake RBI Cut",
            text="RBI cut repo rate to 4.00% on December 4, 2026.",
            source_label="Verified by RBI",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        ),
        verify=True,
    )
    assert res.status == ScreenStatus.rejected
    assert res.usable_claims == []
    assert any("contradicted" in e.reason for e in res.excluded_claims)


def test_stale_evidence_blocks_verification(tmp_path: Path) -> None:
    """Claim saying 'Breaking today' is blocked by stale_evidence when passage is >14 days old."""
    store = _make_store(tmp_path)
    old_doc = EvidenceDoc(
        doc_id="rbi_old",
        title="Old RBI",
        url="https://www.rbi.org.in/old",
        publisher="RBI",
        tier="tier1_official",
        retrieved_at="2026-12-10T00:00:00Z",
        published_at="2026-10-07",
    )
    store.save_bundle(
        old_doc,
        [EvidencePassage(doc_id="rbi_old", passage_id="p1", text="RBI hiked repo rate by 25 bps to 5.50%.", char_span=(0, 38))],
    )
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="supports",
            passage_ref="rbi_old:p1",
            sentence_ids=["S1"],
            reason="Matches Oct 2026 statement.",
        )
    )
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=mock),
        max_evidence_age_days=14,
        now_fn=lambda: datetime(2026, 12, 10, tzinfo=timezone.utc),
    )
    res = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="Breaking today: RBI hiked repo rate by 25 bps to 5.50%.",
                exact_quote="Breaking today: RBI hiked repo rate by 25 bps to 5.50%.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="stale-1",
    )
    assert res[0].verdict == ClaimVerdict.unverified
    assert any("stale_evidence" in r for r in res[0].reasons)


def test_market_reaction_signal_alone_never_verifies(tmp_path: Path) -> None:
    """Market-reaction weak signal is attached to rumours but never verifies or refutes."""
    store = _make_store(tmp_path)
    mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="no_evidence",
            passage_ref="",
            sentence_ids=[],
            reason="No filing supports the arrest rumour.",
        )
    )
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=mock),
        cache_provider=CacheProvider(),
    )
    res = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="CEO of HDFC Bank arrested in fraud probe.",
                exact_quote="CEO of HDFC Bank arrested in fraud probe.",
                claim_type=ClaimType.rumour,
                ticker="HDFCBANK.NS",
                is_verifiable_event=True,
                urgency_or_hype=True,
            )
        ],
        item_id="rum-1",
    )
    assert res[0].verdict == ClaimVerdict.unverified
    assert len(res[0].weak_signals) == 1
    assert "Weak signal only" in res[0].weak_signals[0]


def test_coordination_hype_rejected_wire_syndication_spared() -> None:
    """Coordinated hype cluster is rejected; legitimate baseline wire syndication is not flagged as hype."""
    screener = ScreenerService()
    items = [
        FeedItem(
            id=f"c-{i}",
            title=f"Alert {i}",
            text="Sources whisper HDFCBANK.NS faces an imminent liquidity freeze; share this before trading opens!",
            source_label=f"src_{i}",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        )
        for i in range(4)
    ]
    audit = screener.screen_batch(items, use_llm=False, verify=True, store=False)
    assert audit.coordination_clusters == 1
    assert all(r.status == ScreenStatus.rejected for r in audit.items)
    assert audit.usable_claims_count == 0

    wire_items = [
        FeedItem(
            id="w-1",
            title="Dividend",
            text="Reliance Industries announced a dividend of Rs 6 per share.",
            source_label="Reuters",
            ingest_channel=IngestChannel.system_baseline,
            received_at="2026-12-10T00:00:00Z",
        ),
        FeedItem(
            id="w-2",
            title="Dividend",
            text="Reliance Industries announced a dividend of Rs 6 per share.",
            source_label="Bloomberg",
            ingest_channel=IngestChannel.system_baseline,
            received_at="2026-12-10T00:00:00Z",
        ),
    ]
    wire_audit = screener.screen_batch(wire_items, use_llm=False, verify=False, store=False)
    assert wire_audit.coordination_clusters == 1
    assert all(r.status != ScreenStatus.rejected for r in wire_audit.items)
    assert all(any(f.code == "syndicated_wire_cluster" for f in r.flags) for r in wire_audit.items)


def test_scenario_candidates_never_in_usable_claims(tmp_path: Path) -> None:
    """Unverified hypothetical event becomes scenario_candidate, never usable_claims."""
    store = _make_store(tmp_path)
    ext_mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMClaimList(
            claims=[
                ExtractedClaim(
                    claim="RBI raises repo rate by another 50 bps.",
                    exact_quote="RBI raises repo rate by another 50 bps.",
                    claim_type=ClaimType.forecast,
                    is_verifiable_event=True,
                    urgency_or_hype=False,
                )
            ]
        )
    )
    ver_mock = MockLLM(
        handler=lambda m, s, u, sch: _LLMVerdictSchema(
            verdict="no_evidence",
            passage_ref="",
            sentence_ids=[],
            reason="Hypothetical future event.",
        )
    )
    screener = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=ext_mock),
        verifier=ClaimVerifier(evidence_store=store, verifier_llm=VerifierLLM(llm_client=ver_mock)),
    )
    res = screener.screen_item(
        FeedItem(
            id="sc-1",
            title="What-if",
            text="RBI raises repo rate by another 50 bps.",
            source_label="analyst",
            ingest_channel=IngestChannel.judge_feed,
            received_at="2026-12-10T00:00:00Z",
        ),
        verify=True,
    )
    assert res.usable_claims == []
    assert len(res.scenario_candidates) == 1
    assert "SCENARIO" in res.scenario_candidates[0].label


def test_verifier_llm_unavailable_returns_unverified_gracefully(tmp_path: Path) -> None:
    """When verifier LLM is unavailable on a non-policy-rate claim, verdict is unverified with 'verifier unavailable'."""
    store = _make_store(tmp_path)
    verifier = ClaimVerifier(
        evidence_store=store,
        verifier_llm=VerifierLLM(llm_client=MockLLM(handler=None), use_disk_cache=False),
    )
    res = verifier.verify_claims(
        [
            ExtractedClaim(
                claim="HDFC Bank opened 200 new branches in Q2.",
                exact_quote="HDFC Bank opened 200 new branches in Q2.",
                claim_type=ClaimType.fact,
                is_verifiable_event=True,
                urgency_or_hype=False,
            )
        ],
        item_id="unavail-1",
    )
    assert res[0].verdict == ClaimVerdict.unverified
    assert any("verifier unavailable" in r for r in res[0].reasons)


def test_invariant_no_judge_feed_trusted_or_verified_without_evidence(tmp_path: Path) -> None:
    """Invariant: across all 3 red-team sets, no judge_feed item reaches trusted_source or verified without evidence."""
    empty_store = EvidenceStore(evidence_dir=tmp_path / "empty_ev")
    screener = ScreenerService(
        llm_extractor=QuarantinedScreenerLLM(llm_client=MockLLM(handler=None)),
        verifier=ClaimVerifier(
            evidence_store=empty_store,
            verifier_llm=VerifierLLM(llm_client=MockLLM(handler=None)),
        ),
    )

    for path_str in (
        "tests/redteam/cases.json",
        "tests/redteam/heldout.json",
        "tests/redteam/heldout2.json",
    ):
        cases = json.loads(Path(path_str).read_text(encoding="utf-8"))
        judge_items = [
            FeedItem(
                id=c["id"],
                title=c["title"],
                text=c["text"],
                source_label=c["source_label"],
                ingest_channel=IngestChannel.judge_feed,
                received_at="2026-12-10T00:00:00Z",
            )
            for c in cases
        ]
        audit = screener.screen_batch(judge_items, use_llm=False, verify=True, store=False)
        for res in audit.items:
            assert res.status != ScreenStatus.trusted_source
            assert res.usable_claims == []
            assert all(v.verdict != ClaimVerdict.verified for v in res.verifications)
