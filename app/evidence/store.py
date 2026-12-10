"""JSON-backed evidence store with lightweight pure-Python BM25 retrieval."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_EVIDENCE_DIR = Path("data/evidence")
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


class EvidenceDoc(BaseModel):
    """Metadata for an official, market-data, vendor, or wire-service evidence document."""

    doc_id: str
    title: str
    url: str
    publisher: str
    tier: Literal["tier1_official", "tier2_wire", "tier3_vendor"]
    retrieved_at: str
    published_at: str
    ticker: str | None = None
    filename: str | None = None
    source_type: Literal[
        "official_document_excerpt",
        "exchange_corporate_action",
        "market_data",
        "company_results_excerpt",
        "vendor_fundamental_data",
    ] = "official_document_excerpt"


class EvidencePassage(BaseModel):
    """Short verbatim passage belonging to an EvidenceDoc."""

    doc_id: str
    passage_id: str
    text: str
    char_span: tuple[int, int]
    page: int | None = None


class StoredEvidenceBundle(BaseModel):
    """On-disk JSON bundle for one EvidenceDoc and its passages."""

    doc: EvidenceDoc
    passages: list[EvidencePassage] = Field(default_factory=list)


class EvidenceSearchHit(BaseModel):
    """BM25 search result linking passage text to its document provenance."""

    doc_id: str
    passage_id: str
    citation: str
    text: str
    score: float
    title: str
    url: str
    publisher: str
    tier: Literal["tier1_official", "tier2_wire", "tier3_vendor"]
    source_type: str = "official_document_excerpt"
    published_at: str
    retrieved_at: str


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class EvidenceStore:
    """Manages EvidenceDoc JSON files and BM25 passage retrieval."""

    def __init__(self, evidence_dir: Path | str = DEFAULT_EVIDENCE_DIR) -> None:
        self._dir = Path(evidence_dir)
        self._bundles: dict[str, StoredEvidenceBundle] = {}
        self.reload()

    def reload(self) -> None:
        """Load all JSON evidence bundles from disk."""
        self._bundles.clear()
        if not self._dir.exists():
            return
        for path in sorted(self._dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                bundle = StoredEvidenceBundle.model_validate(raw)
                self._bundles[bundle.doc.doc_id] = bundle
            except Exception:
                continue

    def save_bundle(self, doc: EvidenceDoc, passages: list[EvidencePassage]) -> Path:
        """Persist an EvidenceDoc and its verbatim passages to JSON."""
        self._dir.mkdir(parents=True, exist_ok=True)
        bundle = StoredEvidenceBundle(doc=doc, passages=passages)
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]+", "_", doc.doc_id)
        path = self._dir / f"{safe_id}.json"
        path.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
        self._bundles[doc.doc_id] = bundle
        return path

    def list_docs(self) -> list[EvidenceDoc]:
        """Return all loaded EvidenceDoc metadata records."""
        return [b.doc for b in self._bundles.values()]

    def list_bundles(self) -> list[StoredEvidenceBundle]:
        """Return all loaded StoredEvidenceBundle objects."""
        return list(self._bundles.values())

    def get_passage(self, doc_id: str, passage_id: str) -> tuple[EvidenceDoc, EvidencePassage] | None:
        """Look up a specific passage by doc_id and passage_id."""
        bundle = self._bundles.get(doc_id)
        if bundle is None:
            return None
        for p in bundle.passages:
            if p.passage_id == passage_id:
                return bundle.doc, p
        return None

    def search(self, query: str, top_k: int = 5) -> list[EvidenceSearchHit]:
        """Retrieve top_k passages using Okapi BM25."""
        q_tokens = _tokenize(query)
        if not q_tokens or not self._bundles:
            return []

        records: list[tuple[EvidenceDoc, EvidencePassage, list[str]]] = []
        df: Counter[str] = Counter()

        for bundle in self._bundles.values():
            for passage in bundle.passages:
                tokens = _tokenize(f"{bundle.doc.title} {passage.text}")
                if not tokens:
                    continue
                records.append((bundle.doc, passage, tokens))
                for tok in set(tokens):
                    df[tok] += 1

        n_docs = len(records)
        if n_docs == 0:
            return []

        avgdl = sum(len(r[2]) for r in records) / n_docs
        k1 = 1.5
        b = 0.75
        q_set = set(q_tokens)

        scored: list[EvidenceSearchHit] = []
        for doc, passage, tokens in records:
            tf = Counter(tokens)
            dl = len(tokens)
            score = 0.0
            for term in q_set:
                if term not in tf:
                    continue
                n_qi = df.get(term, 0)
                idf = math.log((n_docs - n_qi + 0.5) / (n_qi + 0.5) + 1.0)
                freq = tf[term]
                denom = freq + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
                score += idf * ((freq * (k1 + 1.0)) / denom)

            if score > 0.0:
                scored.append(
                    EvidenceSearchHit(
                        doc_id=doc.doc_id,
                        passage_id=passage.passage_id,
                        citation=f"{doc.doc_id}:{passage.passage_id}",
                        text=passage.text,
                        score=round(score, 4),
                        title=doc.title,
                        url=doc.url,
                        publisher=doc.publisher,
                        tier=doc.tier,
                        source_type=doc.source_type,
                        published_at=doc.published_at,
                        retrieved_at=doc.retrieved_at,
                    )
                )

        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[: max(1, top_k)]


@lru_cache
def get_evidence_store() -> EvidenceStore:
    """Return the shared EvidenceStore singleton."""
    return EvidenceStore()
