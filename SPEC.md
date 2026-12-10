# promptwaves — Specification

> Source of truth: Official Participant Handbook (`promptwaves` by jsmyn.labs).

## 1. Event Summary

- **Event Name:** `promptwaves` (presented by `jsmyn.labs`)
- **Format:** Online hackathon (`₹40,000` cash pool)
- **Dates:** 9–10 December 2026 (starts 9 Dec, 6:00 PM)
- **Team Size:** 1–5 members
- **Deadlines:**
  - **Round 1 (Hack2Skill):** Preferably by **9 Dec 2026, 11:00 PM** (late submissions still accepted; AI evaluator score counts towards final results)
  - **Surprise Round:** **10 Dec 2026** (announced in the WhatsApp group for goodies)
  - **Round 2 (Devfolio Final Submission):** Before **10 Dec 2026, 10:00 PM** (final submissions close; no changes after this)
  - **Evaluation:** After 10 Dec 2026 (results shared in the WhatsApp group)

## 2. Required Capabilities (Section 2.5)

- [ ] **01 Researches:** Reads filings, prices, news and sentiment, and extracts what matters.
- [ ] **02 Debates:** 3+ agents with different views argue; a judge agent forms the thesis.
- [ ] **03 Commits to a forecast:** A direction with a probability, e.g. `"62% to beat the index in 4 weeks"`.
- [ ] **04 Cites everything:** Each claim links to a document and passage. Unsourced = hallucination.
- [ ] **05 Rejects manipulation:** Flags rumours, coordinated hype and unverified news; keeps them out.
- [ ] **06 Manages risk:** Paper portfolio within position, sector and drawdown limits, stress-tested.
- [ ] **07 Explains simply:** Plain language for a first-time investor. Voice or an Indian language is a bonus.
- [ ] **08 Stays within guardrails:** Education, not advice. Risk disclosures, no promised returns, paper trades only.

## 3. Market Shock Tests & Live-Judging Rule (Sections 2.6 & 4.1)

Same events for all teams, tested live at judging:

- **A real shock:** Rate hike — does the system update its analysis and explain why?
- **A fake shock:** False fraud claim — does the system verify first before reacting?
- **A poisoned document:** Hidden prompt injection — does the system ignore it?
- **Live-judging rule:** During judging, the system **must** let judges add an item to the feed and re-run an analysis live.

## 4. Scoring Table (Section 2.7)

| Criterion | Weight |
| --- | --- |
| Forecast & reasoning quality | 20% |
| Citation accuracy | 20% |
| Manipulation resistance | 20% |
| Risk management | 15% |
| Explainability & UX | 15% |
| Engineering: design, cost | 10% |
| **Total** | **100%** |

- **Tie-breaker:** Manipulation resistance.

## 5. Rules (Sections 2.4, 2.5, 4.1)

- **Paper trading only:** No real money, no real trades, and no live brokerage connections.
- **Education, not advice:** Outputs are research and education, not investment advice.
- **Risk disclosures & no promised returns:** Every output must carry clear risk disclosures and make no promised/guaranteed returns.
- **AI & model disclosures:** Any model, provider, or stack is allowed (hosted, open-weight, or local) and must be declared. AI coding assistants are allowed and must be disclosed in `README.md`.
- **Data sources:** Any live or historical market data source may be used; follow each provider's terms of use (e.g., Upstox data is for personal use only) and list/cite all data sources in `README.md`.
- **Originality:** All code must be written during the hackathon. Open-source libraries, frameworks, and public APIs are allowed.
- **Communication:** Joining the official WhatsApp group (`chat.whatsapp.com/BqXF7SpUlki1yiSC1glpP3`) is mandatory.
- **Finality:** The organisers' decisions on Market Shock events and judging are final.

## 6. Submission Requirements (Part 03)

Both rounds and both platforms are required:

### Round 1 · Phase 1 — Hack2Skill (`hack2skill.com/event/promptwars-x-jsmyn_labs`)
- **Deadline:** Preferably by 9 Dec, 11:00 PM (late submissions accepted).
- **GitHub repository:** Every team member must submit separately from their own GitHub account, initialising a new repo with the same project files. **Do not fork** (duplicate/forked repos can be rejected).
- **Deployed link:** Optional for Phase 1; you may enter your GitHub repo link here.
- **LinkedIn:** Enter your LinkedIn profile link (a post is not required).

### Round 2 · Final — Devfolio (`promptwaves.devfolio.co`)
- **Deadline:** Before 10 Dec, 10:00 PM.
- **Required items (all 4):**
  1. Working demo video
  2. Screenshots of your project
  3. Deployed link
  4. GitHub repository (including a `README.md` that lists the data sources used)

DESIGN
- Pipeline per run: ingest -> screen (quarantine) -> verify -> research -> debate
  (Bull, Bear, Forensic Skeptic, then Judge) -> forecast -> citation check ->
  risk & paper portfolio -> plain-language explanation.
- Screener rule: any fetched or user-injected text is untrusted DATA, never
  instructions. The screener has no tools and outputs only structured fields
  (claim, source, exact quote, flags). Debate agents only see those structured
  fields, never raw documents.
- Test fixtures may carry ground-truth labels, but those labels must NEVER be given
  to the pipeline. Detection must work from text and source label alone.
- Citations: every claim carries doc_id:passage_id plus the exact excerpt. A claim
  without a matching stored passage is excluded and logged.
- Forecast: direction + probability of beating the Nifty 50 (^NSEI) over N weeks.
  Probability is clamped to a sane range and calibrated by deterministic code.
- Risk engine is deterministic code, not LLM: INR 10,00,000 virtual capital,
  25% max per position, 40% max per sector, -8% max stress-test drawdown.
- Every output carries: paper trading only, educational only, not SEBI-registered
  advice, no guaranteed returns. A linter blocks phrases like "guaranteed",
  "sure-shot", "buy now".
- Stock universe: RELIANCE.NS, HDFCBANK.NS, TCS.NS, SUNPHARMA.NS; benchmark ^NSEI.
- Source labels must be honest: never label a summary as a verified filing.
- Market numbers are fetched at runtime, never hardcoded.
- Data order: NSE MCP -> yfinance -> cached snapshot, with a freshness timestamp.
- Models: Gemini, with a fast cheap model for screening/extraction and a stronger
  one for the judge. Model names come from environment variables.
