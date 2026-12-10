promptwaves Evidence Inbox
========================

Place manually downloaded official company results press releases, investor
presentations, or exchange/regulator filings (.pdf or .txt) in this folder.

File naming rule:
  <TICKER>__<doc-type>__<yyyy-mm-dd>.pdf   (or .txt)

Examples:
  TCS.NS__results_press_release__2026-10-09.pdf
  HDFCBANK.NS__exchange_filing__2026-10-19.pdf
  RELIANCE.NS__results_press_release__2026-10-30.txt
  SUNPHARMA.NS__results_press_release__2026-10-28.pdf

Then run:
  python -m scripts.ingest_evidence_inbox
