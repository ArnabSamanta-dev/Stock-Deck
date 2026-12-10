# promptwaves

An autonomous AI research desk for Indian retail investors that researches companies, debates bull/bear/skeptic theses, commits to calibrated forecasts with passage-level citations, rejects manipulation, manages a deterministic paper portfolio, and explains its findings in plain language.

> **Disclaimer:** Paper trading only / educational research, not investment advice. This system is not SEBI-registered investment advice, makes no guaranteed or promised returns, and never executes real trades or connects to live brokerages.

## How to Run Locally

1. Create and activate a Python 3.11+ virtual environment:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS/Linux:
   source .venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Configure environment variables:
   ```bash
   cp .env.example .env
   # Fill in GEMINI_API_KEY and model names in .env
   ```
4. Seed the local market data cache (optional, recommended before demos):
   ```bash
   python -m scripts.seed_cache
   ```
5. Start the server:
   ```bash
   uvicorn app.main:app --reload
   ```
6. Open `http://127.0.0.1:8000` in your browser or check `GET http://127.0.0.1:8000/health`.
7. Run tests:
   ```bash
   pytest
   ```

## Data Sources

Market data is fetched at runtime in priority order (`NSE MCP -> yfinance -> local cache`) with retries, rate limiting, and explicit freshness/source labels:

- **NSE MCP (Primary):** NSE's unauthenticated Streamable HTTP MCP endpoints (`https://mcp.nseindia.in/bhavcopy/cm/mcp` for end-of-day history via `get_stock_history` chunked in 3-month pages and `get_index_history`, and `https://mcp.nseindia.in/cmmkt/mcp` for delayed ~1–3 minute quotes via `cm_get_stock_quote` / `cm_get_index_quote`). **Note:** NSE bhavcopy prices are **unadjusted** (no corporate-action split/bonus adjustments).
- **yfinance (Fallback):** Unofficial Python wrapper around Yahoo Finance (`.NS` equities and `^NSEI` benchmark). Subject to Yahoo Finance availability and rate limits (HTTP 429). Yahoo Finance OHLCV bars are **corporate-action adjusted** (splits/dividends). Used as fallback when NSE MCP is unavailable or returns fewer than `MIN_BARS` (200) bars, and for best-effort optional fundamentals.
- **Local Disk Cache (`data/cache/*.json`):** Stores the most recent successful live `MarketSnapshot` per ticker. Used only when all live providers fail, and always labeled `source: "cache"` with `is_stale: true` and a `freshness_note` showing when it was fetched.
- **Official Evidence Store (`data/evidence/*.json`):** Seeded via `python -m scripts.seed_evidence` with verbatim official excerpts retrieved on `2026-12-10`:
  - RBI Monetary Policy Statement, Dec 2–4, 2026: `https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116`
  - RBI Monetary Policy Statement, Oct 5–7, 2026: `https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=63742`
  - NSE Corporate Actions 2026 (`RELIANCE`, `HDFCBANK`, `TCS`, `SUNPHARMA`): `https://mcp.nseindia.in/bhavcopy/cm/mcp` (`get_corporate_actions`)

> **Provider Terms & Usage:** Follow each data provider's terms of use. All market data surfaced by `promptwaves` is strictly for **educational and research purposes only**, not investment advice.

## Screening and Guardrails

Every incoming feed item (news, filing snippet, or a live item added by a judge) is treated as untrusted **data**, never instructions, and passes through three stages before any downstream agent sees it:

1. **Deterministic Sanitizer (`app/pipeline/sanitizer.py`):** Screens `title`, `source_label`, and `text` independently (tagging every flag with its source field). Normalizes Unicode (NFKC), folds Cyrillic/Greek homoglyphs, checks leetspeak obfuscations, strips invisible zero-width/bidi-override/control characters, removes hidden HTML/Markdown comments and `<script>`/`<style>` blocks, decodes and inspects base64/hex payloads, and strips prompt-injection or hijack spans (English, Hindi Devanagari, Hinglish, and Bengali) while flagging manipulation/hype language.
2. **Centralized, Resilient LLM Extractor (`app/llm/client.py` + `app/agents/screener_llm.py`):** All Gemini calls go through `LLMClient`, which enforces a token-bucket rate limit (`GEMINI_RPM`), bounded concurrency (`GEMINI_MAX_CONCURRENCY`), `429` retry-delay honoring, daily-quota circuit breaking, a model fallback chain (`GEMINI_FALLBACK_MODELS`), and content-hash caching (memory + `data/cache/llm/`). Items already rejected deterministically or deduplicated within a run skip the LLM. If the LLM is unavailable or the circuit is open, extraction degrades gracefully to deterministic sentence-level `unclassified` claims with `llm_unavailable` flagged and status capped at `needs_verification`. Every extracted claim and quote also undergoes a second **claim-level recheck** to drop any instruction that survived extraction.
3. **Deterministic Classifier (`app/pipeline/classifier.py`):** Assigns trust tiers strictly from the **ingest channel** (`system_baseline` allowlist vs. `judge_feed`, which is always `tier5_anonymous_or_user` even if the submitter writes `"Official NSE Filing"`), caps tampered/unverified/fallback items at `needs_verification`, rejects pure injections or guaranteed-return hype, and emits plain-language reasons.

> **Research & Education Only:** `promptwaves` is an educational research prototype, not SEBI-registered investment advice.

## Verification and Evidence

Screened claims are independently fact-checked before entering any research thesis:

1. **Evidence Store (`app/evidence/store.py`):** Stores verbatim official excerpts (RBI Monetary Policy resolutions and NSE corporate actions) as JSON documents under `data/evidence/` and retrieves top-k passages via Okapi BM25 (`GET /api/evidence/search`).
2. **Claim Verification (`app/pipeline/verifier.py` + `app/agents/verifier_llm.py`):** Uses `GEMINI_MODEL_STRONG` (no tools, temperature `0`) to compare each verifiable claim against retrieved passages and structured NSE market-data facts. Every supporting or contradicting quote is post-validated as a verbatim substring of the cited passage (`fabricated_evidence_quote` otherwise).
3. **Independence & Freshness Rules:** A claim becomes `verified` only if supported by at least one `tier1_official` passage or two independent `tier2_wire` publishers. Claims implying `"today"` or `"breaking"` are blocked by `stale_evidence` if the supporting document is older than the freshness window. Market-reaction signals (1d/3d return and volume ratio) are attached as weak signals on company-event rumours and never verify or refute a claim on their own.
4. **Coordination Detection (`app/pipeline/coordination.py`):** Clusters near-duplicate or templated items in a run so coordinated reposts count as **one** source and coordinated hype campaigns are rejected, while legitimate baseline wire syndication is preserved.
5. **Scenario Mode:** Only `verified` claims enter `usable_claims`. Plausible, non-manipulative unverified events (such as hypothetical rate hikes) become `scenario_candidates` labeled `"UNVERIFIED — what-if only, not used in base thesis"`. Contradicted claims and manipulation/hype are placed in `excluded_claims`.

## Models Used

_To be filled in as model integrations are implemented._

## AI Coding Assistants Used

- Antigravity

## Architecture

_To be filled in as pipeline phases are implemented._
