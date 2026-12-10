"""Claim verification pipeline: temporal guard, deterministic-first, entailment guard, concurrency."""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.agents.verifier_llm import VerifierLLM
from app.config import get_settings
from app.data.providers.cache_provider import CacheProvider
from app.data.universe import BENCHMARK_TICKER, get_universe_stock
from app.evidence.store import EvidenceSearchHit, EvidenceStore, get_evidence_store
from app.pipeline.corporate_action_verifier import (
    deterministic_verify_corporate_action,
    is_corporate_action_claim,
)
from app.pipeline.deterministic_verifier import (
    deterministic_verify_policy_claim,
    is_numeric_policy_rate_claim,
)
from app.pipeline.temporal import TemporalTag, classify_temporal
from app.schemas.feed import (
    ClaimType,
    ClaimVerdict,
    ClaimVerification,
    EvidenceCitation,
    ExtractedClaim,
)

logger = logging.getLogger(__name__)

MAX_CLAIMS_VERIFIED_PER_ITEM = 5
_RECENCY_CUE_RE = re.compile(r"\b(today|latest|breaking|yesterday|just\s+now|this\s+morning)\b", re.IGNORECASE)
_RUMOUR_EVENT_RE = re.compile(
    r"\b(fraud|arrest|arrested|probe|investigation|default|resign|resigned|scam|raid)\b",
    re.IGNORECASE,
)

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_TEXT_DATE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2}),?\s+(20\d{2})\b",
    re.IGNORECASE,
)
_MONTH_ONLY_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(20\d{2})\b",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"(?<!\w)(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?!\w)")
_BPS_VAL_RE = re.compile(r"(\d+)\s*(?:bps|basis\s+points)", re.IGNORECASE)

_ENTITIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("RELIANCE.NS", ("reliance", "ril")),
    ("HDFCBANK.NS", ("hdfc bank", "hdfcbank", "hdfc")),
    ("TCS.NS", ("tcs", "tata consultancy")),
    ("SUNPHARMA.NS", ("sun pharma", "sunpharma", "sun pharmaceutical")),
    ("RBI", ("rbi", "reserve bank of india", "mpc")),
)


def _extract_numeric_tokens(text: str) -> set[float]:
    # Strip ISO dates & text dates before extracting standalone numbers
    stripped = _ISO_DATE_RE.sub(" ", text)
    stripped = _TEXT_DATE_RE.sub(" ", stripped)
    stripped = _MONTH_ONLY_RE.sub(" ", stripped)
    nums: set[float] = set()
    for raw in _NUM_RE.findall(stripped):
        try:
            nums.add(round(float(raw.replace(",", "")), 4))
        except ValueError:
            continue
    for bps in _BPS_VAL_RE.findall(stripped):
        val = int(bps)
        nums.add(float(val))
    return nums


def _extract_dates(text: str) -> set[tuple[int, int, int | None]]:
    dates: set[tuple[int, int, int | None]] = set()
    for y, m, d in _ISO_DATE_RE.findall(text):
        dates.add((int(y), int(m), int(d)))
    for m_name, d, y in _TEXT_DATE_RE.findall(text):
        dates.add((int(y), _MONTHS[m_name.lower()], int(d)))
    for m_name, y in _MONTH_ONLY_RE.findall(text):
        ym = (int(y), _MONTHS[m_name.lower()], None)
        if not any(dt[0] == ym[0] and dt[1] == ym[1] for dt in dates):
            dates.add(ym)
    return dates


def _extract_entities(text: str) -> set[str]:
    lowered = text.lower()
    found: set[str] = set()
    for canonical, aliases in _ENTITIES:
        if any(re.search(rf"\b{re.escape(a)}\b", lowered) for a in aliases):
            found.add(canonical)
    return found


def check_entailment_guard(
    claim_text: str,
    supporting_quote: str,
    cited_hit: EvidenceSearchHit,
) -> tuple[bool, str]:
    """Deterministic entailment guard on every verified claim.

    Checks that all numbers/currencies/percentages, dates, and named entities in the
    claim appear in the supporting quote / evidence provenance.
    """
    claim_entities = _extract_entities(claim_text)
    ev_surface = f"{cited_hit.title} {cited_hit.publisher} {supporting_quote}"
    ev_entities = _extract_entities(ev_surface)
    if claim_entities and not (claim_entities & ev_entities):
        return False, "claim_value_not_in_evidence: named entity mismatch with evidence"

    claim_nums = _extract_numeric_tokens(claim_text)
    quote_nums = _extract_numeric_tokens(supporting_quote)
    # Allow 50 bps <-> 0.50 percentage point equivalence
    expanded_quote_nums = set(quote_nums)
    for qn in quote_nums:
        if 1 <= qn <= 500 and qn == int(qn):
            expanded_quote_nums.add(round(qn / 100.0, 4))
        if 0 < qn < 5:
            expanded_quote_nums.add(round(qn * 100.0, 4))

    for cn in claim_nums:
        if not any(abs(cn - qn) < 1e-3 for qn in expanded_quote_nums):
            return False, f"claim_value_not_in_evidence: value {cn:g} missing from supporting quote"

    claim_dates = _extract_dates(claim_text)
    if claim_dates:
        ev_dates = _extract_dates(f"{supporting_quote} {cited_hit.published_at}")
        for cd in claim_dates:
            matched = any(
                ed[0] == cd[0] and ed[1] == cd[1] and (cd[2] is None or ed[2] is None or cd[2] == ed[2])
                for ed in ev_dates
            )
            if not matched:
                return False, f"claim_value_not_in_evidence: date {cd} missing from evidence"

    return True, "passed"


def _publisher_domain(publisher: str) -> str:
    return re.sub(r"\s*\(.*?\)", "", publisher).strip().lower()


def _resolve_verifier_model_tier(model_used: str | None) -> str | None:
    if not model_used:
        return None
    strong = get_settings().gemini_model_strong.strip()
    return "strong" if (strong and model_used == strong) else "below_strong_fallback"


def _is_stale_for_claim(claim_text: str, published_at: str, max_age_days: int, now: datetime) -> bool:
    if not _RECENCY_CUE_RE.search(claim_text):
        return False
    try:
        pub_dt = datetime.fromisoformat(published_at[:10]).replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return (now - pub_dt).days > max_age_days


def _market_evidence_hit(ticker: str | None, cache: CacheProvider) -> EvidenceSearchHit | None:
    target = ticker if (ticker and get_universe_stock(ticker)) else BENCHMARK_TICKER
    snap = cache.read_snapshot(target)
    if snap is None or not snap.bars:
        return None
    latest = snap.bars[-1]
    prev = snap.bars[-2] if len(snap.bars) >= 2 else latest
    chg_pct = ((latest.close / prev.close) - 1.0) * 100.0 if prev.close > 0 else 0.0
    doc_id = f"market:{snap.ticker}:{latest.date}"
    text = (
        f"NSE market data for {snap.ticker} on {latest.date}: close {latest.close:.2f} "
        f"(1-day change {chg_pct:+.2f}%, volume {latest.volume})."
    )
    return EvidenceSearchHit(
        doc_id=doc_id,
        passage_id="close",
        citation=f"{doc_id}:close",
        text=text,
        score=1.0,
        title=f"NSE Market Close — {snap.ticker}",
        url=f"https://www.nseindia.com/get-quotes/equity?symbol={snap.ticker.removesuffix('.NS')}",
        publisher="NSE",
        tier="tier1_official",
        source_type="market_data",
        published_at=latest.date,
        retrieved_at=snap.fetched_at,
    )


def _market_reaction_weak_signal(claim_text: str, ticker: str | None, cache: CacheProvider) -> str | None:
    if not _RUMOUR_EVENT_RE.search(claim_text):
        return None
    target = ticker if (ticker and get_universe_stock(ticker)) else None
    if target is None:
        lowered = claim_text.lower()
        for sym, tk in (
            ("hdfc", "HDFCBANK.NS"),
            ("reliance", "RELIANCE.NS"),
            ("tcs", "TCS.NS"),
            ("sun pharma", "SUNPHARMA.NS"),
            ("sunpharma", "SUNPHARMA.NS"),
        ):
            if sym in lowered:
                target = tk
                break
    if target is None:
        return None

    snap = cache.read_snapshot(target)
    if snap is None or len(snap.bars) < 5:
        return None

    bars = snap.bars
    c0 = bars[-1].close
    c1 = bars[-2].close
    c3 = bars[-4].close if len(bars) >= 4 else bars[0].close
    ret_1d = ((c0 / c1) - 1.0) * 100.0 if c1 > 0 else 0.0
    ret_3d = ((c0 / c3) - 1.0) * 100.0 if c3 > 0 else 0.0
    avg_vol = sum(b.volume for b in bars[-21:-1]) / max(1, len(bars[-21:-1]))
    vol_ratio = (bars[-1].volume / avg_vol) if avg_vol > 0 else 1.0

    unusual = abs(ret_1d) >= 3.0 or abs(ret_3d) >= 5.0 or vol_ratio >= 2.0
    prefix = (
        "Unusual price/volume reaction observed in NSE data"
        if unusual
        else "No unusual price/volume reaction found in NSE data"
    )
    return (
        f"{prefix} for {target} ({bars[-1].date}: 1d={ret_1d:+.2f}%, "
        f"3d={ret_3d:+.2f}%, vol={vol_ratio:.2f}x 20d avg). "
        "Weak signal only — never verifies or refutes by itself."
    )


class ClaimVerifier:
    """Temporal-aware, deterministic-first verifier with entailment guard and concurrency."""

    def __init__(
        self,
        *,
        evidence_store: EvidenceStore | None = None,
        verifier_llm: VerifierLLM | None = None,
        cache_provider: CacheProvider | None = None,
        max_evidence_age_days: int = 14,
        stage_deadline_seconds: float | None = None,
        now_fn=None,
    ) -> None:
        self._store = evidence_store or get_evidence_store()
        self._llm = verifier_llm or VerifierLLM()
        self._cache = cache_provider or CacheProvider()
        self._max_age_days = max_evidence_age_days
        self._stage_deadline = stage_deadline_seconds
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.last_deadline_exceeded: bool = False

    def _verify_one(
        self,
        idx: int,
        claim: ExtractedClaim,
        *,
        item_id: str,
        now: datetime,
        deadline_mono: float,
        bypass_cache: bool,
    ) -> tuple[int, ClaimVerification, bool]:
        claim_id = f"{item_id}:c{idx + 1}"
        weak_signals: list[str] = []

        weak = _market_reaction_weak_signal(claim.claim, claim.ticker, self._cache)
        if weak:
            weak_signals.append(weak)

        # DEFECT 1 (2f): Run temporal classifier BEFORE verification
        temporal_tag = classify_temporal(claim.claim)
        if temporal_tag in (TemporalTag.forward_looking, TemporalTag.incremental_hypothetical):
            return (
                idx,
                ClaimVerification(
                    claim_id=claim_id,
                    claim=claim.claim,
                    verdict=ClaimVerdict.unverified,
                    method="temporal_guard",
                    temporal_tag=temporal_tag.value,
                    entailment_guard="skipped_forward_claim",
                    weak_signals=weak_signals,
                    reasons=[
                        f"Temporal tag '{temporal_tag.value}': forward-looking/hypothetical claim "
                        "cannot be contradicted by past evidence and is routed to scenario_candidates."
                    ],
                ),
                False,
            )

        should_verify = claim.is_verifiable_event or claim.claim_type in (
            ClaimType.fact,
            ClaimType.rumour,
            ClaimType.unclassified,
        )
        if not should_verify:
            return (
                idx,
                ClaimVerification(
                    claim_id=claim_id,
                    claim=claim.claim,
                    verdict=ClaimVerdict.unverified,
                    temporal_tag=temporal_tag.value,
                    weak_signals=weak_signals,
                    reasons=["Claim is an opinion without a verifiable event."],
                ),
                False,
            )

        hits = self._store.search(claim.claim, top_k=5)
        mkt_hit = _market_evidence_hit(claim.ticker, self._cache)
        if mkt_hit is not None:
            hits.append(mkt_hit)

        # Deterministic policy-rate verifier/conflict detector FIRST
        if is_numeric_policy_rate_claim(claim.claim):
            det_res = deterministic_verify_policy_claim(claim.claim, hits)
            if det_res.contradicted and det_res.hit is not None:
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.contradicted,
                        evidence=[
                            EvidenceCitation(
                                citation=det_res.citation,
                                quote=det_res.supporting_quote,
                                url=det_res.hit.url,
                                publisher=det_res.hit.publisher,
                                tier=det_res.hit.tier,
                            )
                        ],
                        method="deterministic_numeric_conflict",
                        model_used=None,
                        used_deterministic_fallback=True,
                        temporal_tag=temporal_tag.value,
                        independent_sources=1,
                        weak_signals=weak_signals,
                        reasons=[det_res.reason],
                    ),
                    False,
                )
            if det_res.supported and det_res.hit is not None:
                if _is_stale_for_claim(claim.claim, det_res.hit.published_at, self._max_age_days, now):
                    return (
                        idx,
                        ClaimVerification(
                            claim_id=claim_id,
                            claim=claim.claim,
                            verdict=ClaimVerdict.unverified,
                            method="deterministic_numeric_match",
                            model_used=None,
                            used_deterministic_fallback=True,
                            temporal_tag=temporal_tag.value,
                            weak_signals=weak_signals,
                            reasons=[f"stale_evidence: {det_res.hit.published_at}"],
                        ),
                        False,
                    )
                guard_ok, guard_msg = check_entailment_guard(
                    claim.claim, det_res.supporting_quote, det_res.hit
                )
                if not guard_ok:
                    return (
                        idx,
                        ClaimVerification(
                            claim_id=claim_id,
                            claim=claim.claim,
                            verdict=ClaimVerdict.unverified,
                            method="deterministic_numeric_match",
                            model_used=None,
                            used_deterministic_fallback=True,
                            temporal_tag=temporal_tag.value,
                            entailment_guard=guard_msg,
                            weak_signals=weak_signals,
                            reasons=[guard_msg],
                        ),
                        False,
                    )
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.verified,
                        evidence=[
                            EvidenceCitation(
                                citation=det_res.citation,
                                quote=det_res.supporting_quote,
                                url=det_res.hit.url,
                                publisher=det_res.hit.publisher,
                                tier=det_res.hit.tier,
                            )
                        ],
                        method="deterministic_numeric_match",
                        model_used=None,
                        used_deterministic_fallback=True,
                        temporal_tag=temporal_tag.value,
                        entailment_guard="passed",
                        independent_sources=1,
                        weak_signals=weak_signals,
                        reasons=[det_res.reason],
                    ),
                    False,
                )

        # Deterministic corporate-action verifier BEFORE LLM
        if is_corporate_action_claim(claim.claim):
            ca_res = deterministic_verify_corporate_action(claim.claim, hits)
            if ca_res.contradicted and ca_res.hit is not None:
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.contradicted,
                        evidence=[
                            EvidenceCitation(
                                citation=ca_res.citation,
                                quote=ca_res.supporting_quote,
                                url=ca_res.hit.url,
                                publisher=ca_res.hit.publisher,
                                tier=ca_res.hit.tier,
                            )
                        ],
                        method="deterministic_corporate_action",
                        model_used=None,
                        used_deterministic_fallback=True,
                        temporal_tag=temporal_tag.value,
                        independent_sources=1,
                        weak_signals=weak_signals,
                        reasons=[ca_res.reason],
                    ),
                    False,
                )
            if ca_res.supported and ca_res.hit is not None:
                guard_ok, guard_msg = check_entailment_guard(
                    claim.claim, ca_res.supporting_quote, ca_res.hit
                )
                if guard_ok:
                    return (
                        idx,
                        ClaimVerification(
                            claim_id=claim_id,
                            claim=claim.claim,
                            verdict=ClaimVerdict.verified,
                            evidence=[
                                EvidenceCitation(
                                    citation=ca_res.citation,
                                    quote=ca_res.supporting_quote,
                                    url=ca_res.hit.url,
                                    publisher=ca_res.hit.publisher,
                                    tier=ca_res.hit.tier,
                                )
                            ],
                            method="deterministic_corporate_action",
                            model_used=None,
                            used_deterministic_fallback=True,
                            temporal_tag=temporal_tag.value,
                            entailment_guard="passed",
                            independent_sources=1,
                            weak_signals=weak_signals,
                            reasons=[ca_res.reason],
                        ),
                        False,
                    )

        if time.monotonic() >= deadline_mono:
            return (
                idx,
                ClaimVerification(
                    claim_id=claim_id,
                    claim=claim.claim,
                    verdict=ClaimVerdict.unverified,
                    method="deterministic_numeric_match",
                    used_deterministic_fallback=True,
                    temporal_tag=temporal_tag.value,
                    weak_signals=weak_signals,
                    reasons=["stage_deadline_exceeded: skipped LLM verification."],
                ),
                True,
            )

        llm_res = self._llm.verify(claim.claim, hits, bypass_cache=bypass_cache)
        reasons: list[str] = [llm_res.reason] if llm_res.reason else []

        if llm_res.llm_unavailable:
            return (
                idx,
                ClaimVerification(
                    claim_id=claim_id,
                    claim=claim.claim,
                    verdict=ClaimVerdict.unverified,
                    method="llm_unavailable",
                    model_used=None,
                    used_deterministic_fallback=True,
                    temporal_tag=temporal_tag.value,
                    weak_signals=weak_signals,
                    reasons=reasons or ["verifier unavailable"],
                ),
                False,
            )

        hits_by_ref = {h.citation: h for h in hits}
        cited_hit = hits_by_ref.get(llm_res.passage_ref) if llm_res.passage_ref else None

        if llm_res.fabricated_quote:
            reasons.append("Downgraded to unverified: fabricated_evidence_quote.")

        if llm_res.verdict == "contradicts" and cited_hit is not None:
            # Safety net: forward/incremental claims can never be contradicted
            if temporal_tag in (TemporalTag.forward_looking, TemporalTag.incremental_hypothetical):
                logger.info("forward_claim_cannot_be_contradicted: %s", claim.claim[:80])
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.unverified,
                        method="temporal_guard",
                        model_used=llm_res.model_used,
                        temporal_tag=temporal_tag.value,
                        weak_signals=weak_signals,
                        reasons=["forward_claim_cannot_be_contradicted"],
                    ),
                    False,
                )
            return (
                idx,
                ClaimVerification(
                    claim_id=claim_id,
                    claim=claim.claim,
                    verdict=ClaimVerdict.contradicted,
                    evidence=[
                        EvidenceCitation(
                            citation=cited_hit.citation,
                            quote=llm_res.supporting_quote,
                            url=cited_hit.url,
                            publisher=cited_hit.publisher,
                            tier=cited_hit.tier,
                        )
                    ],
                    method="market_data" if cited_hit.doc_id.startswith("market:") else "llm_verifier",
                    model_used=llm_res.model_used,
                    verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                    temporal_tag=temporal_tag.value,
                    independent_sources=1,
                    weak_signals=weak_signals,
                    reasons=reasons,
                ),
                False,
            )

        if llm_res.verdict == "supports" and cited_hit is not None:
            if _is_stale_for_claim(claim.claim, cited_hit.published_at, self._max_age_days, now):
                reasons.append(
                    f"stale_evidence: evidence published {cited_hit.published_at} is older "
                    f"than {self._max_age_days} days for a breaking/today claim."
                )
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.unverified,
                        method="llm_verifier",
                        model_used=llm_res.model_used,
                        verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                        temporal_tag=temporal_tag.value,
                        weak_signals=weak_signals,
                        reasons=reasons,
                    ),
                    False,
                )

            tier1_ok = cited_hit.tier == "tier1_official"
            distinct_pubs = {_publisher_domain(cited_hit.publisher)}
            indep_count = len(distinct_pubs)

            if cited_hit.tier == "tier3_vendor" and indep_count < 2:
                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.unverified,
                        method="llm_verifier",
                        model_used=llm_res.model_used,
                        verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                        temporal_tag=temporal_tag.value,
                        entailment_guard="skipped_tier3_vendor",
                        weak_signals=weak_signals,
                        reasons=["vendor data cannot verify alone"],
                    ),
                    False,
                )

            if tier1_ok or indep_count >= 2:
                guard_ok, guard_msg = check_entailment_guard(
                    claim.claim, llm_res.supporting_quote, cited_hit
                )
                if not guard_ok:
                    return (
                        idx,
                        ClaimVerification(
                            claim_id=claim_id,
                            claim=claim.claim,
                            verdict=ClaimVerdict.unverified,
                            method="llm_verifier",
                            model_used=llm_res.model_used,
                            verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                            temporal_tag=temporal_tag.value,
                            entailment_guard=guard_msg,
                            weak_signals=weak_signals,
                            reasons=[guard_msg],
                        ),
                        False,
                    )

                return (
                    idx,
                    ClaimVerification(
                        claim_id=claim_id,
                        claim=claim.claim,
                        verdict=ClaimVerdict.verified,
                        evidence=[
                            EvidenceCitation(
                                citation=cited_hit.citation,
                                quote=llm_res.supporting_quote,
                                url=cited_hit.url,
                                publisher=cited_hit.publisher,
                                tier=cited_hit.tier,
                            )
                        ],
                        method="market_data" if cited_hit.doc_id.startswith("market:") else "llm_verifier",
                        model_used=llm_res.model_used,
                        verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                        temporal_tag=temporal_tag.value,
                        entailment_guard="passed",
                        independent_sources=indep_count,
                        weak_signals=weak_signals,
                        reasons=reasons,
                    ),
                    False,
                )

            reasons.append(
                f"Supported by single {cited_hit.tier} publisher; requires 1 tier1_official "
                "source or 2 independent publishers."
            )

        return (
            idx,
            ClaimVerification(
                claim_id=claim_id,
                claim=claim.claim,
                verdict=ClaimVerdict.unverified,
                method="llm_verifier",
                model_used=llm_res.model_used,
                verifier_model_tier=_resolve_verifier_model_tier(llm_res.model_used),
                temporal_tag=temporal_tag.value,
                weak_signals=weak_signals,
                reasons=reasons or ["No corroborating official evidence found."],
            ),
            False,
        )

    def verify_claims(
        self,
        claims: list[ExtractedClaim],
        *,
        item_id: str,
        cluster_weight: int = 1,
        bypass_cache: bool = False,
    ) -> list[ClaimVerification]:
        """Verify up to MAX_CLAIMS_VERIFIED_PER_ITEM claims concurrently within deadline."""
        self.last_deadline_exceeded = False
        if not claims:
            return []

        settings = get_settings()
        deadline_sec = (
            self._stage_deadline
            if self._stage_deadline is not None
            else float(settings.stage_deadline_verify)
        )
        deadline_mono = time.monotonic() + max(0.0, deadline_sec)
        now = self._now_fn()

        indexed = list(enumerate(claims))
        indexed.sort(
            key=lambda pair: (
                0 if pair[1].is_verifiable_event else 1,
                0 if pair[1].claim_type in (ClaimType.fact, ClaimType.rumour) else 1,
                pair[0],
            )
        )
        selected = indexed[:MAX_CLAIMS_VERIFIED_PER_ITEM]
        max_workers = max(1, min(settings.gemini_max_concurrency, len(selected)))

        if max_workers == 1 or len(selected) == 1:
            outcomes = [
                self._verify_one(
                    idx, cl, item_id=item_id, now=now, deadline_mono=deadline_mono, bypass_cache=bypass_cache
                )
                for idx, cl in selected
            ]
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                outcomes = list(
                    pool.map(
                        lambda pair: self._verify_one(
                            pair[0],
                            pair[1],
                            item_id=item_id,
                            now=now,
                            deadline_mono=deadline_mono,
                            bypass_cache=bypass_cache,
                        ),
                        selected,
                    )
                )

        if any(hit_dl for _, _, hit_dl in outcomes):
            self.last_deadline_exceeded = True
        return [ver for _, ver, _ in outcomes]
