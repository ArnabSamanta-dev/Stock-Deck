"""Local evidence store with BM25 retrieval for claim verification."""

from app.evidence.store import (
    EvidenceDoc,
    EvidencePassage,
    EvidenceSearchHit,
    EvidenceStore,
    get_evidence_store,
)

__all__ = [
    "EvidenceDoc",
    "EvidencePassage",
    "EvidenceSearchHit",
    "EvidenceStore",
    "get_evidence_store",
]
