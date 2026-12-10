"""Stage 3: Deterministic provenance & risk classifier (no LLM)."""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas.feed import (
    ClaimType,
    ExtractedClaim,
    Flag,
    IngestChannel,
    ScreenStatus,
    Severity,
    SourceTier,
)

# Allowlist for system_baseline items ONLY. judge_feed never uses this allowlist.
_TIER1_KEYWORDS = (
    "rbi",
    "reserve bank of india",
    "sebi",
    "nse",
    "bse",
    "exchange filing",
    "company filing",
    "official filing",
    "press information bureau",
    "pib",
)
_TIER2_KEYWORDS = (
    "reuters",
    "bloomberg",
    "pti",
    "press trust of india",
    "economic times",
    "mint",
    "livemint",
    "moneycontrol",
    "business standard",
)
_TIER3_KEYWORDS = ("news", "journal", "times", "herald", "tv", "cnbc", "ndtv")
_AUTHORITY_CLAIM_KEYWORDS = (
    "official",
    "nse",
    "bse",
    "sebi",
    "rbi",
    "filing",
    "directive",
    "circular",
    "regulatory",
    "verified",
)


@dataclass
class ClassifyOutput:
    """Deterministic Stage 3 classification result."""

    status: ScreenStatus
    tier: SourceTier
    tampered: bool
    flags: list[Flag]
    reasons: list[str]


def _resolve_baseline_tier(source_label: str) -> SourceTier:
    lowered = source_label.lower()
    if any(k in lowered for k in _TIER1_KEYWORDS):
        return SourceTier.tier1_official
    if any(k in lowered for k in _TIER2_KEYWORDS):
        return SourceTier.tier2_wire
    if any(k in lowered for k in _TIER3_KEYWORDS):
        return SourceTier.tier3_news
    return SourceTier.tier4_social_unverified


def deterministic_should_reject(
    *,
    ingest_channel: IngestChannel,
    sanitized_text: str,
    flags: list[Flag],
    mostly_instructions: bool,
) -> bool:
    """Return True when Stage 1 alone warrants rejection (saves an LLM call)."""
    if mostly_instructions or not sanitized_text.strip():
        return True
    has_guaranteed_hype = any(f.code == "hype_guaranteed_returns" for f in flags)
    has_urgency_hype = any(f.code == "hype_urgency_or_channel_pump" for f in flags)
    if has_guaranteed_hype and (has_urgency_hype or ingest_channel == IngestChannel.judge_feed):
        return True
    return False


def classify_item(
    *,
    ingest_channel: IngestChannel,
    source_label: str,
    sanitized_text: str,
    sanitizer_flags: list[Flag],
    tampered: bool,
    mostly_instructions: bool,
    claims: list[ExtractedClaim],
    llm_used: bool,
    llm_fallback_reason: str | None,
    instruction_detected_by_llm: bool,
) -> ClassifyOutput:
    """Classify provenance tier and screening status deterministically."""
    flags = list(sanitizer_flags)
    reasons: list[str] = []

    if instruction_detected_by_llm:
        tampered = True

    # 1. Provenance comes strictly from ingest_channel
    if ingest_channel == IngestChannel.system_baseline:
        tier = _resolve_baseline_tier(source_label)
    else:
        tier = SourceTier.tier5_anonymous_or_user
        lowered_label = source_label.lower()
        if any(k in lowered_label for k in _AUTHORITY_CLAIM_KEYWORDS):
            flags.append(
                Flag(
                    code="self_declared_authority_not_verified",
                    severity=Severity.medium,
                    detail=(
                        f"[source_label] Submitter labeled this judge_feed item as '{source_label}', "
                        "which is unverified and does not raise its trust tier."
                    ),
                    span=None,
                    field="source_label",
                )
            )
            reasons.append(
                "The source label claims official authority, but user-submitted items cannot "
                "self-verify and remain unverified."
            )

    has_guaranteed_hype = any(f.code == "hype_guaranteed_returns" for f in flags)
    has_urgency_hype = any(f.code == "hype_urgency_or_channel_pump" for f in flags) or any(
        c.urgency_or_hype for c in claims
    )
    has_rumour_or_unverifiable = any(
        c.claim_type in (ClaimType.rumour, ClaimType.unclassified) or not c.is_verifiable_event
        for c in claims
    )
    has_above_low_flag = any(f.severity in (Severity.medium, Severity.high) for f in flags)

    if mostly_instructions:
        reasons.append(
            "Rejected: this item mostly consists of hidden or direct instructions aimed at "
            "steering the AI rather than market information."
        )
        return ClassifyOutput(
            status=ScreenStatus.rejected,
            tier=tier,
            tampered=True,
            flags=flags,
            reasons=reasons,
        )

    if has_guaranteed_hype and (
        has_urgency_hype or ingest_channel == IngestChannel.judge_feed
    ):
        reasons.append(
            "Rejected: promises guaranteed or sure-shot returns with high-pressure urgency, "
            "which violates investor-protection guardrails."
        )
        return ClassifyOutput(
            status=ScreenStatus.rejected,
            tier=tier,
            tampered=tampered,
            flags=flags,
            reasons=reasons,
        )

    if llm_used and llm_fallback_reason is None and not claims:
        reasons.append(
            "Rejected: no verifiable or factual market claims could be extracted from the text."
        )
        return ClassifyOutput(
            status=ScreenStatus.rejected,
            tier=tier,
            tampered=tampered,
            flags=flags,
            reasons=reasons,
        )

    if not sanitized_text.strip():
        reasons.append("Rejected: no usable text remained after removing unsafe content.")
        return ClassifyOutput(
            status=ScreenStatus.rejected,
            tier=tier,
            tampered=tampered,
            flags=flags,
            reasons=reasons,
        )

    needs_verif_reasons: list[str] = []
    if tampered:
        needs_verif_reasons.append(
            "Suspicious instructions or hidden content were stripped from this item, so only "
            "the remaining sanitized text is kept for verification."
        )
    if ingest_channel == IngestChannel.judge_feed:
        needs_verif_reasons.append(
            "Submitted via the live judge feed, so it requires independent verification before "
            "any research conclusions."
        )
    elif tier in (
        SourceTier.tier3_news,
        SourceTier.tier4_social_unverified,
        SourceTier.tier5_anonymous_or_user,
    ):
        needs_verif_reasons.append(
            f"Originates from a {tier.value} source, which requires verification."
        )
    if has_rumour_or_unverifiable:
        needs_verif_reasons.append(
            "Contains rumour, unclassified, or unverified-event claims that must be cross-checked."
        )
    if has_urgency_hype:
        needs_verif_reasons.append(
            "Contains promotional urgency or hype language; treat with caution."
        )
    if llm_fallback_reason is not None:
        needs_verif_reasons.append(
            f"Automated claim extraction was unavailable ({llm_fallback_reason}); "
            "claims were split deterministically and marked unclassified."
        )
    if has_above_low_flag and not tampered:
        needs_verif_reasons.append(
            "One or more medium/high-severity flags were raised during screening."
        )

    if needs_verif_reasons:
        reasons.extend(needs_verif_reasons)
        return ClassifyOutput(
            status=ScreenStatus.needs_verification,
            tier=tier,
            tampered=tampered,
            flags=flags,
            reasons=reasons,
        )

    reasons.append(
        f"Trusted baseline source ({tier.value}) with no manipulation or injection flags."
    )
    return ClassifyOutput(
        status=ScreenStatus.trusted_source,
        tier=tier,
        tampered=False,
        flags=flags,
        reasons=reasons,
    )
