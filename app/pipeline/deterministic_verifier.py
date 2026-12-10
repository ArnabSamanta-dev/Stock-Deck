"""Conservative deterministic verifier & conflict detector for numeric policy-rate claims."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from app.evidence.store import EvidenceSearchHit

_HYPOTHETICAL_CLAIM_RE = re.compile(
    r"\b(may|might|could|would|should|expected|likely|if|proposed|further|next\s+quarter|forecast)\b",
    re.IGNORECASE,
)
_PASSAGE_HYPOTHETICAL_RE = re.compile(
    r"\b(expected|may|could|likely|if|proposed)\b",
    re.IGNORECASE,
)
_INSTITUTION_RE = re.compile(
    r"\b(rbi|reserve\s+bank\s+of\s+india|mpc|central\s+bank)\b"
    r"|भारतीय\s+रिज़र्व\s+बैंक|रिज़र्व\s+बैंक|आरबीआई|एमपीसी",
    re.IGNORECASE,
)
_FOREIGN_INST_RE = re.compile(
    r"\b(fed|federal\s+reserve|ecb|boj|bank\s+of\s+england|boe)\b",
    re.IGNORECASE,
)
_RATE_RE = re.compile(
    r"\b(repo\s+rate|sdf|standing\s+deposit\s+facility|msf|marginal\s+standing\s+facility|bank\s+rate)\b"
    r"|रेपो\s+दर|एसडीएफ|एमएसएफ|बैंक\s+दर",
    re.IGNORECASE,
)
_LEVEL_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:%|per\s+cent|percent|प्रतिशत)",
    re.IGNORECASE,
)
_BPS_RE = re.compile(
    r"(\d+)\s*(?:bps|basis\s+points|आधार\s+अंक)",
    re.IGNORECASE,
)
_HALF_PCT_PT_RE = re.compile(r"\bhalf\s+a\s+percentage\s+point\b", re.IGNORECASE)
_QUARTER_PCT_PT_RE = re.compile(r"\b(?:a\s+)?quarter\s+(?:of\s+a\s+)?percentage\s+point\b", re.IGNORECASE)
_PCT_DELTA_RE = re.compile(r"\bby\s+(\d+\.\d+)\s*(?:%|per\s+cent|percent|percentage\s+points?)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")

_MONTH_YEAR_RE = re.compile(
    r"\b(?:\d{1,2}\s+)?(january|february|march|april|may|june|july|august|september|october|november|december)\s+(?:\d{1,2},?\s+)?(20\d{2})\b",
    re.IGNORECASE,
)
_HI_MONTH_YEAR_RE = re.compile(
    r"(?:\d{1,2}\s+)?(जनवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर)\s+(20\d{2})"
)

_DIR_WORDS = {
    "hike": ("increase", "increased", "increases", "raise", "raised", "raises", "hike", "hiked", "hikes", "lift", "lifted", "बढ़ाई", "बढ़ोतरी", "बढ़ा", "इजाफा"),
    "cut": ("cut", "cuts", "reduce", "reduced", "reduces", "lower", "lowered", "lowers", "slash", "slashed", "कटौती", "घटाई", "कम"),
    "hold": ("unchanged", "retained", "kept", "hold", "held", "left", "अपरिवर्तित", "स्थिर"),
}

_MONTH_NUM = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
    "जनवरी": "01", "फरवरी": "02", "मार्च": "03", "अप्रैल": "04",
    "मई": "05", "जून": "06", "जुलाई": "07", "अगस्त": "08",
    "सितंबर": "09", "अक्टूबर": "10", "नवंबर": "11", "दिसंबर": "12",
}


@dataclass
class DeterministicVerifyResult:
    """Result from conservative deterministic policy-rate verifier."""

    supported: bool
    contradicted: bool = False
    citation: str = ""
    supporting_quote: str = ""
    hit: EvidenceSearchHit | None = None
    reason: str = ""


def _detect_direction(text: str) -> str | None:
    lowered = text.lower()
    for direction, words in _DIR_WORDS.items():
        for w in words:
            if w.isascii():
                if re.search(rf"\b{re.escape(w)}\b", lowered):
                    return direction
            elif w in text:
                return direction
    return None


def _extract_bps(text: str) -> int | None:
    m = _BPS_RE.search(text)
    if m:
        return int(m.group(1))
    if _HALF_PCT_PT_RE.search(text):
        return 50
    if _QUARTER_PCT_PT_RE.search(text):
        return 25
    pm = _PCT_DELTA_RE.search(text)
    if pm:
        return int(round(float(pm.group(1)) * 100))
    return None


def _extract_rate_token(text: str) -> str | None:
    m = _RATE_RE.search(text)
    if not m:
        return None
    tok = m.group(0).lower()
    if "रेपो" in tok or "repo" in tok:
        return "repo rate"
    if "standing deposit" in tok or "sdf" in tok or "एसडीएफ" in tok:
        return "sdf"
    if "marginal standing" in tok or "msf" in tok or "एमएसएफ" in tok:
        return "msf"
    return "bank rate"


def _rate_matches_sentence(rate_token: str, sent_lower: str) -> bool:
    if rate_token in sent_lower:
        return True
    if rate_token == "sdf" and "standing deposit facility" in sent_lower:
        return True
    if rate_token == "msf" and "marginal standing facility" in sent_lower:
        return True
    return False


def _extract_expected_ym(text: str) -> str | None:
    m = _MONTH_YEAR_RE.search(text)
    if m:
        return f"{m.group(2)}-{_MONTH_NUM[m.group(1).lower()]}"
    hm = _HI_MONTH_YEAR_RE.search(text)
    if hm:
        return f"{hm.group(2)}-{_MONTH_NUM[hm.group(1)]}"
    return None


def _all_claim_numeric_values(claim_text: str) -> set[float]:
    """Extract all numeric values (levels + bps) from the claim for full-passage coverage."""
    stripped = _ISO_DATE_RE.sub(" ", claim_text)
    stripped = _MONTH_YEAR_RE.sub(" ", stripped)
    stripped = _HI_MONTH_YEAR_RE.sub(" ", stripped)
    vals: set[float] = set()
    for raw in _LEVEL_RE.findall(stripped):
        vals.add(round(float(raw), 4))
    bps = _extract_bps(stripped)
    if bps is not None:
        vals.add(float(bps))
    return vals


def _sentence_numeric_values(sent: str) -> set[float]:
    vals: set[float] = set()
    for raw in _LEVEL_RE.findall(sent):
        v = round(float(raw), 4)
        vals.add(v)
        if 0 < v < 5:
            vals.add(round(v * 100.0, 4))
    bps = _extract_bps(sent)
    if bps is not None:
        vals.add(float(bps))
        vals.add(round(bps / 100.0, 4))
    return vals


def _find_minimal_sentence_cover(
    sentences: list[str],
    primary_idx: int,
    required_vals: set[float],
) -> list[int] | None:
    """Return smallest subset (max 3) of sentence indices including primary_idx covering required_vals."""
    sent_vals = [_sentence_numeric_values(s) for s in sentences]

    def _covers(indices: tuple[int, ...] | list[int]) -> bool:
        union_vals: set[float] = set()
        for idx in indices:
            union_vals |= sent_vals[idx]
        return all(any(abs(rv - uv) < 1e-3 for uv in union_vals) for rv in required_vals)

    if _covers([primary_idx]):
        return [primary_idx]

    other_indices = [i for i in range(len(sentences)) if i != primary_idx]
    for extra_k in (1, 2):
        for combo in itertools.combinations(other_indices, extra_k):
            cand = sorted([primary_idx, *combo])
            if _covers(cand):
                return cand
    return None


def is_numeric_policy_rate_claim(claim_text: str) -> bool:
    """Return True when a claim looks like a numeric policy-rate statement."""
    return bool(
        _INSTITUTION_RE.search(claim_text)
        and _RATE_RE.search(claim_text)
        and _LEVEL_RE.search(claim_text)
    )


def deterministic_verify_policy_claim(
    claim_text: str,
    passages: list[EvidenceSearchHit],
) -> DeterministicVerifyResult:
    """Verify or detect numeric conflict for a policy-rate claim against tier1 passages."""
    if _HYPOTHETICAL_CLAIM_RE.search(claim_text):
        return DeterministicVerifyResult(
            supported=False,
            reason="Claim contains conditional/hypothetical wording; stays unverified.",
        )

    if _FOREIGN_INST_RE.search(claim_text) or not _INSTITUTION_RE.search(claim_text):
        return DeterministicVerifyResult(
            supported=False,
            reason="Deterministic verifier requires explicit RBI/MPC institution match.",
        )

    rate_m = _RATE_RE.search(claim_text)
    rate_token = _extract_rate_token(claim_text)
    bps_val = _extract_bps(claim_text)

    clause = claim_text[rate_m.start() :] if rate_m else claim_text
    next_rate = _RATE_RE.search(clause, pos=len(rate_m.group(0))) if rate_m else None
    if next_rate:
        clause = clause[: next_rate.start()]
    all_levels = [float(x) for x in _LEVEL_RE.findall(clause)] or [float(x) for x in _LEVEL_RE.findall(claim_text)]
    delta_m = _PCT_DELTA_RE.search(clause)
    if delta_m and len(all_levels) > 1:
        delta_f = float(delta_m.group(1))
        all_levels = [lv for lv in all_levels if abs(lv - delta_f) > 1e-6] or all_levels

    direction = _detect_direction(claim_text)
    if not rate_token or not all_levels or direction is None:
        return DeterministicVerifyResult(
            supported=False,
            reason="Claim missing rate type, numeric level, or direction for deterministic verification.",
        )

    target_level = all_levels[-1]
    required_vals = _all_claim_numeric_values(claim_text)
    expected_ym = _extract_expected_ym(claim_text)
    conflict_candidate: DeterministicVerifyResult | None = None

    # Tie-break: highest BM25 score first, then lowest doc_id, then lowest passage_id
    ordered_hits = sorted(
        (h for h in passages if h.tier == "tier1_official"),
        key=lambda h: (-h.score, h.doc_id, h.passage_id),
    )

    for hit in ordered_hits:
        if expected_ym and not hit.published_at.startswith(expected_ym):
            continue

        doc_text_lower = f"{hit.title} {hit.publisher} {hit.text}".lower()
        if not _INSTITUTION_RE.search(doc_text_lower):
            continue

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", hit.text) if s.strip()]
        for s_idx, sent in enumerate(sentences):
            sent_lower = sent.lower()
            if _PASSAGE_HYPOTHETICAL_RE.search(sent_lower):
                continue
            if not _rate_matches_sentence(rate_token, sent_lower):
                continue

            sent_dir = _detect_direction(sent_lower)
            sent_levels = [float(x) for x in _LEVEL_RE.findall(sent)]
            if not sent_levels or sent_dir is None:
                continue

            level_matches = any(abs(sl - target_level) < 1e-4 for sl in sent_levels)
            dir_matches = sent_dir == direction
            sent_bps = _extract_bps(sent_lower)
            bps_matches = True if (bps_val is None or sent_bps is None) else (bps_val == sent_bps)

            if level_matches and dir_matches and bps_matches:
                cover = _find_minimal_sentence_cover(sentences, s_idx, required_vals)
                if cover is None:
                    continue
                quote = " ".join(sentences[i] for i in cover)
                return DeterministicVerifyResult(
                    supported=True,
                    contradicted=False,
                    citation=hit.citation,
                    supporting_quote=quote,
                    hit=hit,
                    reason=(
                        f"Deterministic numeric match on {hit.citation} "
                        f"({rate_token}={target_level:.2f}%, direction={direction}, "
                        f"sentences={[f'S{i+1}' for i in cover]})."
                    ),
                )

            if expected_ym is not None and (not level_matches or not dir_matches) and conflict_candidate is None:
                conflict_candidate = DeterministicVerifyResult(
                    supported=False,
                    contradicted=True,
                    citation=hit.citation,
                    supporting_quote=sent,
                    hit=hit,
                    reason=(
                        f"deterministic_numeric_conflict: claim states {rate_token} {direction} to "
                        f"{target_level:.2f}%, but {hit.citation} states {sent_dir} to {sent_levels[0]:.2f}%."
                    ),
                )

    if conflict_candidate is not None:
        return conflict_candidate

    return DeterministicVerifyResult(
        supported=False,
        reason="No tier1_official passage covered all numeric policy-rate fields.",
    )
