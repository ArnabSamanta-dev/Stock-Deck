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
4. Seed market data, official evidence, and prewarm caches (recommended before live demos):
   ```bash
   python -m scripts.seed_cache
   python -m scripts.seed_evidence_all
   python -m scripts.backtest_quant
   python -m scripts.prewarm_analysis
   ```
5. Start the server (serves both the FastAPI backend and the built React UI in `frontend/dist/`):
   ```bash
   uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
6. Open `http://127.0.0.1:8000` in your browser or check `GET http://127.0.0.1:8000/health`.
   - For frontend hot-reload development, run `cd frontend && npm run dev` alongside `uvicorn` and open `http://localhost:5173`.
7. Run the full verification suite:
   ```bash
   pytest -v
   python -m scripts.run_redteam --offline
   python -m scripts.run_redteam --set heldout --offline
   python -m scripts.run_redteam --set heldout2 --offline
   cd frontend && npm run build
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

All LLM model names are configured via environment variables in `.env` (see `.env.example`) and routed through the centralized `LLMClient` (`app/llm/client.py`) with token-bucket rate limiting, per-model daily quota tracking, and content-hash caching:

- **Fast Role (`GEMINI_MODEL_FAST`, default `gemini-3.5-flash-lite`):** Used for quarantined claim extraction (`app/agents/screener_llm.py`) and the three debate agents (`BullAgent`, `BearAgent`, `ForensicSkepticAgent` when `DEBATER_MODEL_ROLE=fast`).
- **Strong Role (`GEMINI_MODEL_STRONG`, default `gemini-3.8-flash`):** Used for claim verification (`app/agents/verifier_llm.py`) and the Chief Research Judge (`app/agents/judge.py`).
- **Fallback Chain (`GEMINI_FALLBACK_MODELS`, default `gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash,gemini-3.5-flash-lite,gemini-2.5-flash`):** Automatically used when a primary model hits per-minute/daily quota or 5xx availability errors. Each report records `judge_model_tier` and `debaters_model_tier`.
- **Deterministic Non-LLM Components:** Sanitization, coordination detection, numeric policy-rate & corporate-action verification, FactSheet construction, quant heuristic (`[0.40, 0.60]`), probability calibration (`[0.35, 0.65]` + evidence shrink), output linting, and the entire Risk Engine & Paper Portfolio (`app/risk/`) use **zero LLMs**.

## AI Coding Assistants Used

- Antigravity

## Architecture

1. **Market Data Layer (`app/data/`):** Fetches ~1 year of daily OHLCV bars and quotes for `RELIANCE.NS`, `HDFCBANK.NS`, `TCS.NS`, `SUNPHARMA.NS`, and benchmark `^NSEI` in priority order `NSE MCP -> yfinance -> local disk cache`, computing deterministic technical/relative-strength/beta features (`app/data/features.py`) and data-quality notes.
2. **Quarantined Screening & Coordination (`app/pipeline/sanitizer.py`, `classifier.py`, `coordination.py`, `screener.py`):** Treats all feed/judge-injected text (`title`, `source_label`, `text`) as untrusted data, strips injections/hidden markup, detects near-duplicate coordinated campaigns, and enforces channel-based provenance (`judge_feed` is always `tier5_anonymous_or_user`).
3. **Verbatim Verification & Scenario Routing (`app/evidence/store.py`, `verifier.py`, `deterministic_verifier.py`, `corporate_action_verifier.py`):** Verifies past/current claims against official RBI, NSE corporate-action, and Q2 FY27 results excerpts using deterministic matchers first and verbatim-by-construction sentence IDs (`S1, S2...`) with an entailment guard second. Forward-looking/hypothetical claims are routed strictly to `scenario_candidates`.
4. **Fact Sheet, Multi-Agent Debate & Judge (`app/analysis/fact_sheet.py`, `app/agents/debaters.py`, `judge.py`):** Builds a capped, verbatim `FactSheet` (30 facts max) with explicit `evidence_gaps`. `BullAgent`, `BearAgent`, and `ForensicSkepticAgent` argue concurrently from `FactSheet` IDs only; every argument with unknown `fact_ids` or ungrounded numbers is dropped into `dropped_arguments`. The `Judge` synthesizes surviving views into a `Verdict`.
5. **Calibrated Forecast, Diff & Output Linter (`app/analysis/forecast.py`, `engine.py`, `linter.py`):** Blends Judge and Quant probabilities (`0.75 / 0.25` default), clamps to `[0.35, 0.65]`, applies evidence shrink factors (`0.7x` / `0.8x`), applies unified direction bands (`>=0.55` outperform, `<=0.45` underperform), logs to `data/ledger/forecasts.jsonl`, computes `Diff` with per-item `reason_codes`, and redacts any advisory/guaranteed-return phrasing.
6. **Deterministic Risk Engine & Paper Portfolio (`app/risk/`):** Starts with `INR 10,00,000` virtual cash (`data/paper_portfolio.json`), enforces whole shares, `0.1%` paper fee, `25%` position cap, `40%` sector cap, `10%` min cash, and no shorting (`limits.py`), proposes inverse-vol + forecast-tilted allocations (`allocator.py`), computes historical VaR/CVaR/correlation/HHI/beta (`metrics.py`), runs 5+ stress scenarios (`stress.py`), and triggers proportional de-risking proposals on `-8%` drawdown breaches (`guard.py`).
7. **Web UI (`frontend/`):** React + Vite + Tailwind dashboard served by FastAPI (`/`), supporting SSE live progress (`/api/analyze/stream`), live judge feed injection & 5 shock presets, debate/citation/gap inspection, paper-portfolio controls, an EN / हिंदी plain-language explainer, and browser Web Speech API (`window.speechSynthesis`) voice readout.
