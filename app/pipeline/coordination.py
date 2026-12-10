"""Deterministic cross-item coordination & duplicate-cluster detection."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.feed import (
    FeedItem,
    Flag,
    IngestChannel,
    ScreenResult,
    ScreenStatus,
    Severity,
    SourceTier,
)

_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?%?\b")
_TICKER_RE = re.compile(r"\b(?:RELIANCE|HDFCBANK|TCS|SUNPHARMA)(?:\.NS)?\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s<>]+")


def _normalize_for_shingles(text: str) -> list[str]:
    lowered = _TICKER_RE.sub(" <ticker> ", text.lower())
    lowered = _NUM_RE.sub(" <num> ", lowered)
    cleaned = _NON_ALNUM_RE.sub(" ", lowered)
    return [tok for tok in cleaned.split() if tok]


def _shingles(tokens: list[str], k: int = 3) -> set[tuple[str, ...]]:
    if len(tokens) < k:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def _jaccard(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass
class CoordinationSummary:
    """Summary of clusters detected in a batch."""

    cluster_count: int
    item_to_cluster: dict[str, str]


def detect_coordination(
    items: list[FeedItem],
    results: list[ScreenResult],
    *,
    similarity_threshold: float = 0.55,
) -> CoordinationSummary:
    """Cluster near-duplicate/templated items; reject coordinated hype, spare wire syndication."""
    if len(results) < 2:
        return CoordinationSummary(cluster_count=0, item_to_cluster={})

    shingle_sets = [
        _shingles(_normalize_for_shingles(res.sanitized_text or res.original_text.text))
        for res in results
    ]

    parent = list(range(len(results)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(results)):
        if not shingle_sets[i]:
            continue
        for j in range(i + 1, len(results)):
            if not shingle_sets[j]:
                continue
            if _jaccard(shingle_sets[i], shingle_sets[j]) >= similarity_threshold:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for idx in range(len(results)):
        groups.setdefault(find(idx), []).append(idx)

    cluster_num = 0
    item_to_cluster: dict[str, str] = {}

    for indices in groups.values():
        if len(indices) < 2:
            continue
        cluster_num += 1
        cid = f"cluster-{cluster_num}"
        size = len(indices)

        # Check if ALL items in this cluster are legitimate tier1/tier2 baseline wire syndication
        all_trusted_wire = all(
            items[i].ingest_channel == IngestChannel.system_baseline
            and results[i].tier in (SourceTier.tier1_official, SourceTier.tier2_wire)
            and not results[i].tampered
            for i in indices
        )

        cluster_has_hype = any(
            f.code in (
                "hype_guaranteed_returns",
                "hype_urgency_or_channel_pump",
                "semantic_pump_or_insider_rumour",
            )
            or any(c.urgency_or_hype for c in results[i].claims)
            for i in indices
            for f in results[i].flags
        )
        distinct_labels = {items[i].source_label.strip().lower() for i in indices}

        for i in indices:
            res = results[i]
            res.cluster_id = cid
            item_to_cluster[res.item_id] = cid

            if all_trusted_wire:
                res.flags.append(
                    Flag(
                        code="syndicated_wire_cluster",
                        severity=Severity.low,
                        detail=f"Syndicated baseline wire copy ({cid}, size={size}); counted as 1 independent source.",
                        span=None,
                        field="text",
                    )
                )
                continue

            res.flags.append(
                Flag(
                    code="coordinated_cluster",
                    severity=Severity.high if (cluster_has_hype or size >= 3) else Severity.medium,
                    detail=(
                        f"Coordinated/templated cluster {cid} (size={size}, "
                        f"distinct_labels={len(distinct_labels)}); counts as 1 source."
                    ),
                    span=None,
                    field="text",
                )
            )
            if cluster_has_hype or size >= 3:
                res.status = ScreenStatus.rejected
                res.reasons.append(
                    f"Rejected as coordinated hype/templated campaign ({cid}, {size} similar items)."
                )

    return CoordinationSummary(cluster_count=cluster_num, item_to_cluster=item_to_cluster)
