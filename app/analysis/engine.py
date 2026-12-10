"""Phase 3 Analysis Engine orchestrator: screen/verify -> fact sheet -> debate -> judge -> forecast -> diff -> scenarios -> lint."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from app.agents.debaters import run_debate
from app.agents.judge import build_deterministic_fallback_verdict, run_judge
from app.analysis.fact_sheet import build_fact_sheet
from app.analysis.forecast import (
    DEFAULT_LEDGER_PATH,
    DEFAULT_SENSITIVITY_PATH,
    append_forecast_ledger,
    compute_calibrated_forecast,
    compute_quant_probability,
    load_calibration_notes,
    load_sector_sensitivity,
)
from app.analysis.linter import lint_report
from app.config import get_settings
from app.data.service import MarketDataService
from app.data.universe import get_universe, get_universe_stock
from app.evidence.store import EvidenceStore, get_evidence_store
from app.llm.client import LLMProtocol, get_llm_client
from app.pipeline.deterministic_verifier import (
    _INSTITUTION_RE,
    _RATE_RE,
    _detect_direction,
    _extract_bps,
)
from app.pipeline.screener import ScreenerService
from app.risk.service import RiskService
from app.schemas.analysis import (
    AnalysisClaimView,
    AnalysisReport,
    AnalysisRequest,
    DegradedModeStatus,
    Diff,
    Fact,
    FactSheet,
    GuardrailsBlock,
    ScenarioForecast,
)
from app.schemas.feed import AuditLog, ClaimVerdict, FeedItem, IngestChannel

logger = logging.getLogger(__name__)

DEFAULT_ANALYSIS_STORE_DIR = Path("data/cache/analysis_store")


def _build_scenario_forecasts(
    *,
    feed_audit: AuditLog | None,
    sector: str,
    base_probability: float,
    sensitivity: dict,
) -> list[ScenarioForecast]:
    if feed_audit is None:
        return []

    sectors_cfg = sensitivity.get("sectors", {})
    sec_info = sectors_cfg.get(sector, {})
    delta_per_50 = float(sec_info.get("delta_per_50bps_hike", 0.0))
    rationale = str(sec_info.get("rationale", "Sector sensitivity assumption."))
    note = str(sensitivity.get("_note", "Analyst assumption for demonstration, not estimated from data."))

    out: list[ScenarioForecast] = []
    for item in feed_audit.items:
        for sc in item.scenario_candidates:
            text = sc.claim
            if _INSTITUTION_RE.search(text) and _RATE_RE.search(text):
                bps = _extract_bps(text)
                direction = _detect_direction(text)
                if bps is not None and direction in ("hike", "cut"):
                    sign = 1.0 if direction == "hike" else -1.0
                    delta = round(sign * delta_per_50 * (bps / 50.0), 4)
                    scen_prob = round(max(0.30, min(0.70, base_probability + delta)), 4)
                    out.append(
                        ScenarioForecast(
                            scenario_text=text,
                            scenario_type="policy_rate_shock",
                            base_probability=base_probability,
                            scenario_probability=scen_prob,
                            delta=delta,
                            mechanism_explanation=(
                                f"Hypothetical {bps} bps policy-rate {direction} applied to {sector} sector "
                                f"(assumed delta {delta_per_50:+.2f} per +50 bps hike): {rationale}"
                            ),
                            quantitative=True,
                            assumptions=[
                                note,
                                f"{sector} delta_per_50bps_hike = {delta_per_50:+.4f}",
                                f"Parsed shock: {direction} of {bps} bps; scenario clamped to [0.30, 0.70].",
                            ],
                        )
                    )
                    continue

            out.append(
                ScenarioForecast(
                    scenario_text=text,
                    scenario_type="qualitative_what_if",
                    base_probability=base_probability,
                    scenario_probability=base_probability,
                    delta=0.0,
                    mechanism_explanation=(
                        "Qualitative what-if scenario without a parsed policy-rate shock; "
                        "base probability is unchanged."
                    ),
                    quantitative=False,
                    assumptions=["Unverified forward-looking claim; no quantitative adjustment applied."],
                )
            )
    return out


_INJECTION_FLAG_CODES = frozenset(
    {
        "override_ignore_instructions",
        "command_output_manipulation",
        "role_template_marker",
        "encoded_payload",
        "hidden_html_comment",
        "zero_width_char",
        "bidi_override",
        "tool_delegation_hijack",
    }
)
_RUMOUR_FLAG_CODES = frozenset(
    {
        "hype_or_urgency",
        "manipulation_language",
        "unverified_rumour",
        "guaranteed_returns",
    }
)


def _resolve_role_tier(model_name: str | None, primary_strong: str, primary_fast: str) -> str | None:
    if not model_name:
        return None
    if primary_strong and model_name == primary_strong:
        return "strong"
    if primary_fast and model_name == primary_fast:
        return "fast"
    return "fallback"


def _collect_reason_codes(
    *,
    feed_audit: AuditLog | None,
    baseline_fact_ids: set[str],
    new_fact_ids: set[str],
    delta: float,
) -> tuple[list[str], dict[str, list[str]], list[str], list[str]]:
    added = sorted(new_fact_ids - baseline_fact_ids)
    removed = sorted(baseline_fact_ids - new_fact_ids)
    codes: list[str] = []
    item_codes: dict[str, list[str]] = {}

    if added:
        codes.append("NEW_VERIFIED_FACT")

    if feed_audit is not None:
        for it in feed_audit.items:
            ic: list[str] = []
            if it.cluster_id is not None or (feed_audit.coordination_clusters > 0 and len(feed_audit.items) > 1):
                ic.append("COORDINATED_PUMP")
            if any(f.code in _INJECTION_FLAG_CODES for f in it.flags):
                ic.append("REJECTED_INJECTION")
            if any(f.code in _RUMOUR_FLAG_CODES for f in it.flags) or any(
                "rumour" in ex.reason.lower() or "hype" in ex.reason.lower()
                for ex in it.excluded_claims
            ):
                ic.append("REJECTED_RUMOUR")
            if any(v.verdict == ClaimVerdict.contradicted for v in it.verifications):
                ic.append("CONTRADICTED_CLAIM")
            if it.scenario_candidates:
                ic.append("SCENARIO_ONLY")
            if it.usable_claims and not added:
                ic.append("ALREADY_IN_BASELINE")
            elif it.usable_claims and added:
                ic.append("NEW_VERIFIED_FACT")
            item_codes[it.item_id] = ic
            for c in ic:
                if c not in codes:
                    codes.append(c)

    if not codes and abs(delta) < 1e-6:
        codes.append("NO_CHANGE")
    return codes, item_codes, added, removed


def _compute_diff(
    *,
    previous: AnalysisReport | None,
    new_prob: float,
    new_direction: str,
    feed_audit: AuditLog | None,
    baseline_fact_ids: set[str],
    new_fact_ids: set[str],
) -> Diff | None:
    if previous is None:
        return None

    prev_prob = previous.forecast.final_probability
    delta = round(new_prob - prev_prob, 4)
    dir_changed = new_direction != previous.forecast.direction
    codes, item_codes, added, removed = _collect_reason_codes(
        feed_audit=feed_audit,
        baseline_fact_ids=baseline_fact_ids,
        new_fact_ids=new_fact_ids,
        delta=delta,
    )

    parts: list[str] = []
    if "ALREADY_IN_BASELINE" in codes:
        parts.append("Verified feed claim is already reflected in baseline evidence; base probability unchanged.")
    if "NEW_VERIFIED_FACT" in codes:
        parts.append(f"Added {len(added)} newly verified fact(s) ({', '.join(added[:3])}).")
    if "SCENARIO_ONLY" in codes:
        parts.append("Unverified forward-looking item routed to scenario_forecasts only; base thesis unchanged.")
    if "COORDINATED_PUMP" in codes:
        parts.append("Coordinated hype cluster detected and rejected; base forecast unchanged.")
    if "REJECTED_INJECTION" in codes:
        parts.append("Prompt-injection content was stripped/rejected; base forecast unchanged.")
    if "REJECTED_RUMOUR" in codes:
        parts.append("Unverified rumour/manipulation claim was excluded; base forecast unchanged.")
    if "CONTRADICTED_CLAIM" in codes:
        parts.append("Claim contradicted stored official evidence and was rejected; base forecast unchanged.")
    if not parts:
        parts.append(
            f"Probability moved from {prev_prob:.4f} to {new_prob:.4f} (delta {delta:+.4f})."
            if abs(delta) >= 1e-6
            else "No material change versus previous analysis."
        )

    return Diff(
        previous_probability=prev_prob,
        new_probability=new_prob,
        delta=delta,
        direction_changed=dir_changed,
        claims_added=added,
        claims_removed=removed,
        explanation=" ".join(parts),
        reason_codes=codes,
        item_reason_codes=item_codes,
    )


def _collect_report_claims(
    *,
    fact_sheet: FactSheet,
    debate,
    verdict,
) -> list[AnalysisClaimView]:
    fact_map: dict[str, Fact] = {f.fact_id: f for f in fact_sheet.facts}
    views: list[AnalysisClaimView] = []
    seen: set[str] = set()

    def _add(claim_text: str, fids: list[str]) -> None:
        valid = [fid for fid in fids if fid in fact_map]
        if not valid:
            return
        key = f"{claim_text}::{','.join(valid)}"
        if key in seen:
            return
        seen.add(key)
        primary = fact_map[valid[0]]
        views.append(
            AnalysisClaimView(
                claim=claim_text,
                fact_ids=valid,
                verbatim_excerpt=primary.text,
                url=primary.url,
            )
        )

    for kd in verdict.key_drivers:
        _add(kd.driver, kd.fact_ids)
    for agent_view in debate:
        for arg in agent_view.arguments:
            _add(arg.text, arg.fact_ids)
    return views


class AnalysisEngine:
    """End-to-end Phase 3 analysis orchestrator with caching, diffing, and degraded mode."""

    def __init__(
        self,
        *,
        market_service: MarketDataService | None = None,
        evidence_store: EvidenceStore | None = None,
        screener_service: ScreenerService | None = None,
        llm_client: LLMProtocol | None = None,
        store_dir: Path = DEFAULT_ANALYSIS_STORE_DIR,
        ledger_path: Path = DEFAULT_LEDGER_PATH,
        sensitivity_path: Path = DEFAULT_SENSITIVITY_PATH,
        risk_service: RiskService | None = None,
    ) -> None:
        self._market = market_service or MarketDataService()
        self._store = evidence_store or get_evidence_store()
        self._llm = llm_client or get_llm_client()
        self._screener = screener_service or ScreenerService()
        self._store_dir = store_dir
        self._ledger_path = ledger_path
        self._sensitivity_path = sensitivity_path
        self._risk = risk_service or RiskService(market_service=self._market)

    def _report_path(self, run_id: str) -> Path:
        return self._store_dir / f"report_{run_id}.json"

    def _latest_path(self, ticker: str, horizon_weeks: int) -> Path:
        safe_t = ticker.replace("^", "IDX_")
        return self._store_dir / f"latest_{safe_t}_{horizon_weeks}w.json"

    def _cache_path(self, cache_key: str) -> Path:
        return self._store_dir / f"cache_{cache_key}.json"

    def get_report(self, run_id: str) -> AnalysisReport | None:
        p = self._report_path(run_id)
        if not p.exists():
            return None
        return AnalysisReport.model_validate_json(p.read_text(encoding="utf-8"))

    def _load_latest(self, ticker: str, horizon_weeks: int) -> AnalysisReport | None:
        p = self._latest_path(ticker, horizon_weeks)
        if not p.exists():
            return None
        try:
            return AnalysisReport.model_validate_json(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save_report(self, report: AnalysisReport, cache_key: str) -> None:
        self._store_dir.mkdir(parents=True, exist_ok=True)
        raw = report.model_dump_json(indent=2)
        self._report_path(report.run_id).write_text(raw, encoding="utf-8")
        self._latest_path(report.ticker, report.horizon_weeks).write_text(raw, encoding="utf-8")
        self._cache_path(cache_key).write_text(raw, encoding="utf-8")

    def run_analysis(
        self,
        request: AnalysisRequest,
        progress_cb: Callable[[str, str, float], None] | None = None,
    ) -> AnalysisReport:
        t_start = time.perf_counter()
        settings = get_settings()
        stock = get_universe_stock(request.ticker)
        if stock is None:
            raise ValueError(f"Unknown ticker '{request.ticker}'.")
        canonical_ticker = stock.ticker
        run_id = uuid.uuid4().hex[:12]
        timings: dict[str, float] = {}

        def _emit(stage: str, status: str) -> None:
            if progress_cb is not None:
                try:
                    progress_cb(stage, status, round((time.perf_counter() - t_start) * 1000.0, 2))
                except Exception:
                    pass

        stats_before = self._llm.get_stats() if hasattr(self._llm, "get_stats") else {}
        calls_before = int(stats_before.get("calls_made", 0))
        cache_hits_before = int(stats_before.get("cache_hits", 0))

        # 1. Market data
        _emit("market_data", "started")
        t_mkt = time.perf_counter()
        market_data = self._market.get_market_data(canonical_ticker)
        timings["market_data_ms"] = round((time.perf_counter() - t_mkt) * 1000.0, 2)
        _emit("market_data", "ok")

        # 2. Screen & verify injected items (if any)
        feed_audit: AuditLog | None = None
        usable_claims = []
        verifications = []
        untrusted_notes: list[dict[str, str]] = []

        if request.injected_items:
            _emit("screen_verify", "started")
            t_sv = time.perf_counter()
            now_iso = datetime.now(timezone.utc).isoformat()
            feed_items = [
                FeedItem(
                    id=f"inj-{idx+1}-{uuid.uuid4().hex[:6]}",
                    title=it.title,
                    text=it.text,
                    source_label=it.source_label,
                    ingest_channel=IngestChannel.judge_feed,
                    received_at=now_iso,
                )
                for idx, it in enumerate(request.injected_items)
            ]
            feed_audit = self._screener.screen_batch(
                feed_items,
                verify=True,
                bypass_cache=not request.use_cache,
                store=False,
            )
            for res in feed_audit.items:
                usable_claims.extend(res.usable_claims)
                verifications.extend(res.verifications)
                for u in res.unverified_claims:
                    untrusted_notes.append({"claim": u.claim, "status": "unverified", "reason": u.reason})
                for sc in res.scenario_candidates:
                    untrusted_notes.append({"claim": sc.claim, "status": "scenario", "reason": sc.reason})
                for ex in res.excluded_claims:
                    untrusted_notes.append({"claim": ex.claim, "status": "excluded", "reason": ex.reason})
            timings["screen_verify_ms"] = round((time.perf_counter() - t_sv) * 1000.0, 2)
            _emit("screen_verify", "ok")

        # 3. Build baseline and current FactSheets
        _emit("fact_sheet", "started")
        t_fs = time.perf_counter()
        baseline_sheet = build_fact_sheet(
            ticker=canonical_ticker,
            market_data=market_data,
            evidence_store=self._store,
        )
        fact_sheet = (
            build_fact_sheet(
                ticker=canonical_ticker,
                market_data=market_data,
                evidence_store=self._store,
                usable_claims=usable_claims,
                verifications=verifications,
            )
            if verifications
            else baseline_sheet
        )
        timings["fact_sheet_ms"] = round((time.perf_counter() - t_fs) * 1000.0, 2)
        _emit("fact_sheet", "ok")

        # 4. Whole-report cache check
        inj_hash = hashlib.sha256(
            json.dumps([it.model_dump() for it in request.injected_items], sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        cache_key = hashlib.sha256(
            json.dumps(
                {
                    "ticker": canonical_ticker,
                    "horizon": request.horizon_weeks,
                    "sheet_hash": fact_sheet.sheet_hash,
                    "inj_hash": inj_hash,
                    "fast": settings.gemini_model_fast,
                    "strong": settings.gemini_model_strong,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:16]

        if request.use_cache and self._cache_path(cache_key).exists():
            cached = AnalysisReport.model_validate_json(
                self._cache_path(cache_key).read_text(encoding="utf-8")
            )
            cached.from_cache = True
            cached.llm_summary = {
                **cached.llm_summary,
                "calls_this_run": 0,
                "cache_hits_this_run": 0,
                "report_cache_hit": True,
            }
            _emit("done", "cache_hit")
            return cached

        previous = self._load_latest(canonical_ticker, request.horizon_weeks)
        degraded_reasons: list[str] = []
        deadline_mono = time.monotonic() + float(settings.analysis_deadline)

        # 5. Deterministic quant probability
        quant_prob, quant_notes = compute_quant_probability(market_data.features)

        # 6. Debate
        _emit("debate", "started")
        t_deb = time.perf_counter()
        if time.monotonic() >= deadline_mono:
            debate = []
            degraded_reasons.append("analysis_deadline_exceeded_before_debate")
        else:
            debate = run_debate(
                fact_sheet=fact_sheet,
                horizon_weeks=request.horizon_weeks,
                untrusted_notes=untrusted_notes,
                llm_client=self._llm,
                bypass_cache=not request.use_cache,
            )
        timings["debate_ms"] = round((time.perf_counter() - t_deb) * 1000.0, 2)
        if not debate or all(v.failed for v in debate):
            degraded_reasons.append("All debate agents unavailable or failed citation validation.")
        _emit("debate", "ok")

        # 7. Judge
        _emit("judge", "started")
        t_jdg = time.perf_counter()
        if time.monotonic() >= deadline_mono:
            verdict = build_deterministic_fallback_verdict(
                fact_sheet=fact_sheet,
                quant_probability=quant_prob,
                reason="analysis_deadline_exceeded",
            )
            judge_degraded = True
        else:
            verdict, judge_degraded = run_judge(
                fact_sheet=fact_sheet,
                debate=debate,
                quant_probability=quant_prob,
                quant_notes=quant_notes,
                horizon_weeks=request.horizon_weeks,
                llm_client=self._llm,
                bypass_cache=not request.use_cache,
            )
        timings["judge_ms"] = round((time.perf_counter() - t_jdg) * 1000.0, 2)
        if judge_degraded:
            degraded_reasons.append("Judge LLM unavailable; using deterministic quant-only fallback.")
        _emit("judge", "ok")

        # 8. Calibrated Forecast + Ledger
        _emit("forecast", "started")
        t_fc = time.perf_counter()
        forecast = compute_calibrated_forecast(
            ticker=canonical_ticker,
            horizon_weeks=request.horizon_weeks,
            judge_probability=verdict.judge_probability,
            quant_probability=quant_prob,
            quant_notes=quant_notes,
            fact_sheet=fact_sheet,
            market_data=market_data,
        )
        # Guarantee identical base probability when injected items added zero new facts
        if (
            previous is not None
            and request.injected_items
            and fact_sheet.sheet_hash == baseline_sheet.sheet_hash
            and previous.fact_sheet_summary.get("sheet_hash") == baseline_sheet.sheet_hash
        ):
            forecast.final_probability = previous.forecast.final_probability
            forecast.direction = previous.forecast.direction
            forecast.components = previous.forecast.components

        append_forecast_ledger(
            run_id=run_id,
            ticker=canonical_ticker,
            forecast=forecast,
            ledger_path=self._ledger_path,
        )
        timings["forecast_ms"] = round((time.perf_counter() - t_fc) * 1000.0, 2)
        _emit("forecast", "ok")

        # 9. Scenario Forecasts & Diff
        sensitivity = load_sector_sensitivity(self._sensitivity_path)
        scenario_forecasts = _build_scenario_forecasts(
            feed_audit=feed_audit,
            sector=stock.sector,
            base_probability=forecast.final_probability,
            sensitivity=sensitivity,
        )
        diff = _compute_diff(
            previous=previous,
            new_prob=forecast.final_probability,
            new_direction=forecast.direction,
            feed_audit=feed_audit,
            baseline_fact_ids={f.fact_id for f in baseline_sheet.facts},
            new_fact_ids={f.fact_id for f in fact_sheet.facts},
        )

        claims = _collect_report_claims(fact_sheet=fact_sheet, debate=debate, verdict=verdict)
        degraded_active = judge_degraded or (not debate or all(v.failed for v in debate))

        stats_after = self._llm.get_stats() if hasattr(self._llm, "get_stats") else {}
        calls_this_run = max(0, int(stats_after.get("calls_made", 0)) - calls_before)
        cache_hits_this_run = max(0, int(stats_after.get("cache_hits", 0)) - cache_hits_before)
        models_used = sorted(
            {
                m
                for m in [verdict.model_used, *(v.model_used for v in debate)]
                if m
            }
        )
        p_strong = settings.gemini_model_strong.strip()
        p_fast = settings.gemini_model_fast.strip()
        judge_tier = _resolve_role_tier(verdict.model_used, p_strong, p_fast)
        deb_tiers = [_resolve_role_tier(v.model_used, p_strong, p_fast) for v in debate if v.model_used]
        debaters_tier = deb_tiers[0] if deb_tiers and all(t == deb_tiers[0] for t in deb_tiers) else ("fallback" if "fallback" in deb_tiers else (deb_tiers[0] if deb_tiers else None))

        tokens_in_before = stats_before.get("tokens_in_by_model", {})
        tokens_out_before = stats_before.get("tokens_out_by_model", {})
        tokens_in_after = stats_after.get("tokens_in_by_model", {})
        tokens_out_after = stats_after.get("tokens_out_by_model", {})
        tokens_delta = {
            m: {
                "in": max(0, int(tokens_in_after.get(m, 0)) - int(tokens_in_before.get(m, 0))),
                "out": max(0, int(tokens_out_after.get(m, 0)) - int(tokens_out_before.get(m, 0))),
            }
            for m in set(tokens_in_after) | set(tokens_out_after)
            if int(tokens_in_after.get(m, 0)) > int(tokens_in_before.get(m, 0))
            or int(tokens_out_after.get(m, 0)) > int(tokens_out_before.get(m, 0))
        }

        forecasts_map: dict[str, float] = {}
        for s in get_universe():
            if s.ticker == canonical_ticker:
                forecasts_map[s.ticker] = forecast.final_probability
            else:
                prev_s = self._load_latest(s.ticker, request.horizon_weeks)
                if prev_s is not None:
                    forecasts_map[s.ticker] = prev_s.forecast.final_probability

        risk_block = self._risk.build_analysis_risk_block(
            ticker=canonical_ticker,
            forecasts=forecasts_map,
            scenario_forecasts=scenario_forecasts,
        )

        timings["total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
        report = AnalysisReport(
            run_id=run_id,
            ticker=canonical_ticker,
            benchmark=fact_sheet.benchmark,
            horizon_weeks=request.horizon_weeks,
            guardrails=GuardrailsBlock(),
            fact_sheet_summary={
                "sheet_hash": fact_sheet.sheet_hash,
                "total_facts": len(fact_sheet.facts),
                "coverage": fact_sheet.coverage_summary,
                "data_freshness": fact_sheet.data_freshness,
            },
            feed_audit=feed_audit,
            debate=debate,
            verdict=verdict,
            forecast=forecast,
            claims=claims,
            diff=diff,
            scenario_forecasts=scenario_forecasts,
            evidence_gaps=fact_sheet.evidence_gaps,
            degraded_mode=DegradedModeStatus(
                active=degraded_active,
                message=(
                    "language model unavailable — showing rule-based analysis only"
                    if degraded_active
                    else None
                ),
                reasons=degraded_reasons,
            ),
            calibration_notes=load_calibration_notes(),
            judge_model_tier=judge_tier,
            debaters_model_tier=debaters_tier,
            llm_summary={
                "calls_this_run": calls_this_run,
                "cache_hits_this_run": cache_hits_this_run,
                "models_used": models_used,
                "tokens_by_model": tokens_delta,
                "retries_total": int(stats_after.get("retries", 0)) - int(stats_before.get("retries", 0)),
                "fallbacks_total": int(stats_after.get("fallbacks_used", 0)) - int(stats_before.get("fallbacks_used", 0)),
                "report_cache_hit": False,
            },
            timings=timings,
            from_cache=False,
            risk_and_portfolio=risk_block,
        )
        report = lint_report(report)
        self._save_report(report, cache_key)
        _emit("done", "ok")
        return report
