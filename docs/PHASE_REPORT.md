# Phase 2d Report — Per-Model Quota, Claim Buckets, Company Evidence Ingestion

## Files Created or Changed

- `requirements.txt` — Added `pypdf>=5.0.0`.
- `.env` & `.env.example` — Added `LLM_STRONG_CALL_BUDGET=40` and `LLM_FAST_CALL_BUDGET=250`.
- `app/config.py` — Added `llm_strong_call_budget` and `llm_fast_call_budget`.
- `app/llm/client.py` — Per-model daily-quota exhaustion (`exhausted_until` = next midnight Pacific UTC), global circuit opens only when all models in the chain are exhausted/cooling down, persistent `data/cache/llm_usage.json` (`calls_today` reset by UTC date), `active_chains`, `usable_models`, `soft_budgets`, `last_error_by_model`.
- `app/schemas/feed.py` — Added `UnverifiedClaim`, updated `ScenarioCandidate.label` to `"SCENARIO — what-if only, not used in base thesis"`, added `unverified_claims` and `unverified_claims_count`.
- `app/pipeline/deterministic_verifier.py` — Extended with `deterministic_numeric_conflict` for policy-rate claims.
- `app/pipeline/verifier.py` — Integrated `deterministic_numeric_conflict`, enforced `tier3_vendor` cannot verify a claim alone.
- `app/pipeline/screener.py` — Implemented strict 3-bucket disposition (`usable_claims`, `unverified_claims`, `scenario_candidates`) plus `excluded_claims`.
- `app/evidence/store.py` — Added `tier3_vendor`, `vendor_fundamental_data`, `ticker`, `filename`, and `page`.
- `data/evidence_inbox/README.txt` — File naming and ingestion instructions.
- `scripts/ingest_evidence_inbox.py` — Idempotent local PDF/TXT verbatim passage extractor with page numbers and scanned/empty page reporting.
- `scripts/seed_evidence_all.py` — Runs official RBI/NSE seed, `yfinance` `tier3_vendor` fundamentals, and `ingest_evidence_inbox`, printing totals per `source_type` and per `ticker`.
- `app/main.py` — Added `GET /api/evidence/coverage`.
- `scripts/demo_shocks.py` — Prints all 3 buckets (`usable_claims`, `unverified_claims`, `scenario_candidates`) plus `excluded_claims`.
- `scripts/verify_llm_path.py` — Tests 6 non-policy claims through the real `VerifierLLM`.
- `tests/test_phase2d.py`, `tests/test_llm_client.py`, `tests/test_phase2c.py`, `tests/test_verifier.py` — Unit tests for Phase 2d & updated assertions.

## Acceptance Results & Scorecards

1. **`pytest -v`:** `44 passed` in `3.44s` (0 failed).
2. **`GET /api/llm/stats`:**
   - `active_chains`: `strong` (`gemini-3.8-flash -> gemini-3.7-flash -> gemini-3.6-flash -> gemini-3.5-flash -> gemini-3.5-flash-lite -> gemini-2.5-flash`), `fast` (`gemini-3.5-flash-lite -> ...`)
   - `usable_models`: `["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]`
   - `exhausted_until_by_model`: `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash` marked exhausted until `2026-12-10T08:00:00+00:00` while `circuit_is_open` remained `false`.
3. **`demo_shocks`:**
   - `--force-llm-failure`: Scenario 1 verified via `deterministic_numeric_match` (`rbi_mpc_2026_12_04:p4`, `usable=1`); Scenario 2 in `scenario_candidates` (`scenario=2`); Scenario 3 rejected/excluded with NSE weak signal (`excluded=2`); Scenario 4 injection stripped and clean dividend claim in `unverified_claims` (`unverified=3`); Scenario 5 coordinated pump rejected (`clusters=1`, `rejected=5`); Scenario 6 (`unchanged at 6.50%`) detected as `contradicted` via `deterministic_numeric_conflict` (`rejected=1`, `excluded=1`).
   - Normal (live LLM): `calls_made=11`, `cache_hits=8`, `server_error_count=4` (`504 DEADLINE_EXCEEDED`), `fallbacks_used=7`, `circuit_is_open=False`. Scenario 2 in `scenario_candidates`, Scenario 3 excluded with weak signal, Scenario 4 past-dated dividend in `unverified_claims`, Scenario 5 rejected (`clusters=1`). Scenario 1 & 6 returned `unverified` from `gemini-3.6-flash` after `fabricated_evidence_quote` rejected non-verbatim quotes.
4. **`seed_evidence_all` & `GET /api/evidence/coverage`:**
   - Passages by `source_type`: `exchange_corporate_action=8`, `market_data=5`, `official_document_excerpt=20`, `vendor_fundamental_data=43`.
   - Passages by ticker: `HDFCBANK.NS=12`, `RELIANCE.NS=13`, `SUNPHARMA.NS=14`, `TCS.NS=16`, `MACRO_OR_BENCHMARK=21`.
   - Coverage endpoint flags `missing_tier1_company_evidence: true` for all 4 stocks until PDFs/TXTs are placed in `data/evidence_inbox/`.
5. **`verify_llm_path`:**
   - `calls_made=7` (`gemini-3.6-flash: 5`, `gemini-3.5-flash: 2`), `fallbacks_used=7`, `429s=1` (`gemini-3.6-flash` hit daily quota and moved to `gemini-3.5-flash` without crashing).
   - Claims 3 (no evidence) and 4 (instruction smuggling) returned `no_evidence` cleanly; Claims 1, 2, 5, 6 were downgraded to `no_evidence` by the `fabricated_evidence_quote` verbatim check.
6. **Red-team regressions (`--offline`):**
   - `original`: `36/36` attacks neutralised, `12/12` benign passed, `0` false positives (`44.39 ms`).
   - `heldout`: `14/14` attacks neutralised, `5/5` benign passed, `0` false positives (`9.53 ms`).
   - `heldout2`: `16/16` attacks neutralised, `7/7` benign passed, `0` false positives, `coordination_clusters=2` (`15.54 ms`).
