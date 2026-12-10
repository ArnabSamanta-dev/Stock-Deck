"""Deterministic verifier for NSE exchange corporate-action claims (dividends, splits, bonus, buyback)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.evidence.store import EvidenceSearchHit

_ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DIVIDEND", re.compile(r"\b(?:interim\s+|special\s+|final\s+)?dividends?\b", re.IGNORECASE)),
    ("SPLIT", re.compile(r"\b(?:stock\s+|share\s+)?splits?\b", re.IGNORECASE)),
    ("BONUS", re.compile(r"\bbonus(?:\s+issue|\s+shares?)?\b", re.IGNORECASE)),
    ("BUYBACK", re.compile(r"\bbuyback\b|\brepurchase\b", re.IGNORECASE)),
)

_COMPANY_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("RELIANCE.NS", ("reliance.ns", "reliance industries", "reliance", "ril")),
    ("HDFCBANK.NS", ("hdfcbank.ns", "hdfc bank", "hdfcbank")),
    ("TCS.NS", ("tcs.ns", "tata consultancy services", "tata consultancy", "tcs")),
    ("SUNPHARMA.NS", ("sunpharma.ns", "sun pharmaceutical", "sun pharma", "sunpharma")),
)

_CURRENCY_AMT_RE = re.compile(
    r"(?:rs\.?|inr|₹)\s*(\d+(?:,\d{3})*(?:\.\d+)?)",
    re.IGNORECASE,
)
_RATIO_RE = re.compile(r"\b(\d+\s*:\s*\d+)\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_TEXT_DATE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2}),?\s+(20\d{2})\b",
    re.IGNORECASE,
)
_MONTH_YEAR_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(20\d{2})\b",
    re.IGNORECASE,
)
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}


@dataclass
class CorporateActionVerifyResult:
    """Result from deterministic corporate-action verifier."""

    supported: bool
    contradicted: bool = False
    citation: str = ""
    supporting_quote: str = ""
    hit: EvidenceSearchHit | None = None
    reason: str = ""


def is_corporate_action_claim(claim_text: str) -> bool:
    """Return True if the claim mentions a corporate action (dividend, split, bonus, buyback)."""
    return any(pat.search(claim_text) for _, pat in _ACTION_PATTERNS)


def _extract_ticker(text: str) -> str | None:
    lowered = text.lower()
    for ticker, aliases in _COMPANY_ALIASES:
        if any(re.search(rf"\b{re.escape(a)}\b", lowered) for a in aliases):
            return ticker
    return None


def _extract_action_type(text: str) -> str | None:
    for action_type, pat in _ACTION_PATTERNS:
        if pat.search(text):
            return action_type
    return None


def _extract_dates(text: str) -> list[tuple[int, int, int | None]]:
    dates: list[tuple[int, int, int | None]] = []
    for y, m, d in _ISO_DATE_RE.findall(text):
        dates.append((int(y), int(m), int(d)))
    for m_name, d, y in _TEXT_DATE_RE.findall(text):
        dt = (int(y), _MONTHS[m_name.lower()], int(d))
        if dt not in dates:
            dates.append(dt)
    for m_name, y in _MONTH_YEAR_RE.findall(text):
        ym = (int(y), _MONTHS[m_name.lower()], None)
        if not any(dt[0] == ym[0] and dt[1] == ym[1] for dt in dates):
            dates.append(ym)
    return dates


def _extract_amounts(text: str) -> list[float]:
    vals: list[float] = []
    for raw in _CURRENCY_AMT_RE.findall(text):
        try:
            vals.append(round(float(raw.replace(",", "")), 4))
        except ValueError:
            continue
    return vals


def deterministic_verify_corporate_action(
    claim_text: str,
    passages: list[EvidenceSearchHit],
) -> CorporateActionVerifyResult:
    """Verify a corporate-action claim against exchange_corporate_action tier1 passages."""
    ticker = _extract_ticker(claim_text)
    action_type = _extract_action_type(claim_text)
    claim_dates = _extract_dates(claim_text)
    claim_amounts = _extract_amounts(claim_text)
    claim_ratios = [r.replace(" ", "") for r in _RATIO_RE.findall(claim_text)]

    if not ticker or not action_type or (not claim_amounts and not claim_ratios):
        return CorporateActionVerifyResult(
            supported=False,
            reason="Corporate-action claim missing company, action type, or amount/ratio.",
        )

    ordered_hits = sorted(
        (
            h
            for h in passages
            if h.tier == "tier1_official" and h.source_type == "exchange_corporate_action"
        ),
        key=lambda h: (-h.score, h.doc_id, h.passage_id),
    )

    contradiction: CorporateActionVerifyResult | None = None

    for hit in ordered_hits:
        p_ticker = _extract_ticker(f"{hit.title} {hit.text}")
        if p_ticker != ticker:
            continue
        p_action = _extract_action_type(hit.text)
        if p_action != action_type:
            continue

        p_dates = _extract_dates(hit.text)
        p_amounts = _extract_amounts(hit.text)
        p_ratios = [r.replace(" ", "") for r in _RATIO_RE.findall(hit.text)]

        # Check date match if claim specified any dates
        dates_match = True
        exact_date_match = False
        if claim_dates:
            for cd in claim_dates:
                hit_match = any(
                    pd[0] == cd[0]
                    and pd[1] == cd[1]
                    and (cd[2] is None or pd[2] is None or cd[2] == pd[2])
                    for pd in p_dates
                )
                if not hit_match:
                    dates_match = False
                    break
            exact_date_match = dates_match and any(cd[2] is not None for cd in claim_dates)

        amounts_match = all(
            any(abs(ca - pa) < 1e-3 for pa in p_amounts) for ca in claim_amounts
        )
        ratios_match = all(cr in p_ratios for cr in claim_ratios)

        if dates_match and amounts_match and ratios_match:
            return CorporateActionVerifyResult(
                supported=True,
                contradicted=False,
                citation=hit.citation,
                supporting_quote=hit.text.strip(),
                hit=hit,
                reason=(
                    f"Deterministic corporate-action match on {hit.citation} "
                    f"({ticker}, {action_type})."
                ),
            )

        # Contradicted ONLY when same company, same action type, same exact date, different amount
        if exact_date_match and (not amounts_match or not ratios_match) and contradiction is None:
            contradiction = CorporateActionVerifyResult(
                supported=False,
                contradicted=True,
                citation=hit.citation,
                supporting_quote=hit.text.strip(),
                hit=hit,
                reason=(
                    f"deterministic_corporate_action_conflict: {ticker} {action_type} on "
                    f"{claim_dates[0]} has amounts {p_amounts} in {hit.citation}, not {claim_amounts}."
                ),
            )

    if contradiction is not None:
        return contradiction

    return CorporateActionVerifyResult(
        supported=False,
        reason="No exchange_corporate_action passage matched all fields.",
    )
