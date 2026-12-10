"""Deterministic temporal classifier for claims (past/current vs forward/hypothetical)."""

from __future__ import annotations

import re
from enum import Enum


class TemporalTag(str, Enum):
    """Temporal classification of a financial claim."""

    past_or_current_fact = "past_or_current_fact"
    forward_looking = "forward_looking"
    incremental_hypothetical = "incremental_hypothetical"
    unclear = "unclear"


_FORWARD_RE = re.compile(
    r"\b(will|would|could|may|might|shall|expected\s+to|likely\s+to|plans?\s+to|"
    r"scheduled\s+to|to\s+raise\s+at\s+the\s+next\s+meeting|next\s+meeting|"
    r"next\s+quarter|next\s+month|next\s+year|suppose|what\s+if|scenario)\b"
    r"|\bif\b[^.?!]{0,40}\b(raises?|cuts?|hikes?|increases?)\b"
    r"|\b202[7-9]\b",
    re.IGNORECASE,
)

_PAST_DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\s+(?:\d{1,2},?\s+)?202[0-6]|"
    r"q[1-4](?::|\s+)202[0-6](?:-\d{2})?)\b",
    re.IGNORECASE,
)

_INCREMENTAL_CHANGE_RE = re.compile(
    r"(?:\b(?:further|another|additional|again|more)\b[^.?!]{0,40}"
    r"\b(?:hike|cut|raise|raises|increase|increases|reduction|bps|basis\s+points|%)\b)"
    r"|(?:\b(?:hike|cut|raise|raises|increase|reduction)\b[^.?!]{0,40}"
    r"\b(?:further|another|additional|again|more)\b)"
    r"|(?:(?:एक\s+और|और|अगली|आगे)[^।.]{0,30}(?:बढ़ोतरी|कटौती|बढ़ा|दर))"
    r"|(?:\b(?:ek\s+aur|aur|agli|agla)\b[^.?!]{0,30}\b(?:hike|cut|rate|badhotri)\b)",
    re.IGNORECASE,
)

_PAST_OR_CURRENT_VERB_RE = re.compile(
    r"\b(increased|raised|hiked|lifted|cut|reduced|lowered|kept|left|retained|held|"
    r"announced|reported|declared|acquired|expanded|stood|is|has|had|was|were)\b"
    r"|बढ़ाई|घटाई|किया|की|हुई|हो\s+गई",
    re.IGNORECASE,
)


def classify_temporal(claim_text: str) -> TemporalTag:
    """Classify a claim's temporal framing deterministically."""
    if _FORWARD_RE.search(claim_text):
        return TemporalTag.forward_looking

    if _INCREMENTAL_CHANGE_RE.search(claim_text) and not _PAST_DATE_RE.search(claim_text):
        return TemporalTag.incremental_hypothetical

    if _PAST_OR_CURRENT_VERB_RE.search(claim_text) or _PAST_DATE_RE.search(claim_text):
        return TemporalTag.past_or_current_fact

    return TemporalTag.unclear
