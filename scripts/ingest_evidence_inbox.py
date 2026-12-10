"""Ingest manually downloaded PDF/TXT official documents from data/evidence_inbox/."""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfReader

from app.data.universe import get_universe_stock
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceStore

DEFAULT_INBOX_DIR = Path("data/evidence_inbox")
_FILENAME_RE = re.compile(r"^([A-Za-z0-9.^]+)__([A-Za-z0-9_-]+)__(\d{4}-\d{2}-\d{2})$")


def _split_verbatim_passages(text: str, min_chars: int = 400, max_chars: int = 900) -> list[str]:
    """Split text into 2-5 sentence (400-900 char) verbatim passages."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    passages: list[str] = []
    buf: list[str] = []
    buf_len = 0

    for sent in sentences:
        if len(sent) > max_chars:
            if buf:
                passages.append(" ".join(buf))
                buf = []
                buf_len = 0
            for start in range(0, len(sent), max_chars):
                passages.append(sent[start : start + max_chars].strip())
            continue

        if buf and (buf_len + len(sent) + 1 > max_chars or len(buf) >= 5):
            passages.append(" ".join(buf))
            buf = [sent]
            buf_len = len(sent)
        else:
            buf.append(sent)
            buf_len += len(sent) + (1 if buf_len else 0)
            if buf_len >= min_chars and len(buf) >= 2:
                passages.append(" ".join(buf))
                buf = []
                buf_len = 0

    if buf:
        passages.append(" ".join(buf))
    return passages


def ingest_inbox(
    inbox_dir: Path = DEFAULT_INBOX_DIR,
    store: EvidenceStore | None = None,
) -> dict[str, object]:
    """Ingest .pdf and .txt files in inbox_dir idempotently."""
    target_store = store or EvidenceStore()
    now = datetime.now(timezone.utc).isoformat()
    files_processed: list[dict[str, object]] = []
    problems: list[str] = []

    if not inbox_dir.exists():
        return {"files_processed": [], "problems": [f"Inbox directory {inbox_dir} does not exist."]}

    candidates = sorted(
        p for p in inbox_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".pdf", ".txt") and p.name.lower() != "readme.txt"
    )

    for path in candidates:
        m = _FILENAME_RE.match(path.stem)
        if not m:
            problems.append(
                f"{path.name}: skipped (expected <TICKER>__<doc-type>__<yyyy-mm-dd>.pdf/.txt)"
            )
            continue

        ticker_raw, doc_type_raw, pub_date = m.groups()
        ticker = ticker_raw.upper()
        stock = get_universe_stock(ticker)
        publisher = stock.name if stock else ticker
        doc_type_lower = doc_type_raw.lower()
        is_results = any(k in doc_type_lower for k in ("result", "press", "earnings"))
        source_type = "company_results_excerpt" if is_results else "official_document_excerpt"

        doc_id = f"inbox_{re.sub(r'[^a-zA-Z0-9_]+', '_', path.stem.lower())}"
        passages: list[EvidencePassage] = []
        skipped_pages: list[int] = []
        cursor = 0

        try:
            if path.suffix.lower() == ".txt":
                raw_text = path.read_text(encoding="utf-8", errors="replace")
                chunks = _split_verbatim_passages(raw_text)
                if not chunks:
                    skipped_pages.append(1)
                for idx, chunk in enumerate(chunks, start=1):
                    passages.append(
                        EvidencePassage(
                            doc_id=doc_id,
                            passage_id=f"p1_{idx}",
                            text=chunk,
                            char_span=(cursor, cursor + len(chunk)),
                            page=1,
                        )
                    )
                    cursor += len(chunk) + 1
            else:
                reader = PdfReader(str(path))
                for page_idx, page in enumerate(reader.pages, start=1):
                    page_text = (page.extract_text() or "").strip()
                    chunks = _split_verbatim_passages(page_text)
                    if not chunks:
                        skipped_pages.append(page_idx)
                        continue
                    for idx, chunk in enumerate(chunks, start=1):
                        passages.append(
                            EvidencePassage(
                                doc_id=doc_id,
                                passage_id=f"p{page_idx}_{idx}",
                                text=chunk,
                                char_span=(cursor, cursor + len(chunk)),
                                page=page_idx,
                            )
                        )
                        cursor += len(chunk) + 1
        except Exception as exc:
            problems.append(f"{path.name}: failed to read ({type(exc).__name__}: {exc})")
            continue

        if skipped_pages:
            problems.append(f"{path.name}: skipped empty/scanned pages {skipped_pages}")

        if not passages:
            problems.append(f"{path.name}: produced 0 text passages")
            continue

        doc = EvidenceDoc(
            doc_id=doc_id,
            title=f"{publisher} — {doc_type_raw.replace('_', ' ')} ({pub_date})",
            url=f"inbox://{path.name}",
            publisher=publisher,
            tier="tier1_official",
            retrieved_at=now,
            published_at=pub_date,
            ticker=ticker,
            filename=path.name,
            source_type=source_type,  # type: ignore[arg-type]
        )
        target_store.save_bundle(doc, passages)
        files_processed.append(
            {"filename": path.name, "doc_id": doc_id, "ticker": ticker, "passages": len(passages)}
        )

    return {"files_processed": files_processed, "problems": problems}


def main() -> int:
    summary = ingest_inbox()
    processed = summary["files_processed"]
    problems = summary["problems"]
    print("=== Evidence Inbox Ingestion Summary ===")
    print(f"Files ingested: {len(processed)}")
    for item in processed:
        print(f"  - {item['filename']} -> {item['doc_id']} ({item['passages']} passages)")
    if problems:
        print(f"Problems / Skipped ({len(problems)}):")
        for p in problems:
            print(f"  - {p}")
    else:
        print("Problems / Skipped: None")
    return 0


if __name__ == "__main__":
    sys.exit(main())
