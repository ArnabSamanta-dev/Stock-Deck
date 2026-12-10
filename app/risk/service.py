"""Shared deterministic RiskService coordinating portfolio, limits, allocator, metrics, stress, and guard."""

from __future__ import annotations

from pathlib import Path
import time

from app.data.service import MarketDataService
from app.data.universe import get_universe, get_universe_stock
from app.pipeline.deterministic_verifier import _detect_direction, _extract_bps
from app.risk.allocator import propose_allocation
from app.risk.guard import evaluate_drawdown_guard
from app.risk.limits import check_order, evaluate_portfolio_limits
from app.risk.metrics import compute_risk_metrics
from app.risk.portfolio import (
    DEFAULT_PORTFOLIO_PATH,
    DEFAULT_TRADES_LOG_PATH,
    apply_paper_order,
    load_portfolio,
    recompute_portfolio_weights,
    reset_portfolio,
    save_portfolio,
)
from app.risk.stress import DEFAULT_PRICE_SENSITIVITY_PATH, run_stress_tests
from app.schemas.analysis import ScenarioForecast
from app.schemas.market import FeatureSet, PriceBar
from app.schemas.risk import (
    AllocationProposal,
    CustomStressRequest,
    Order,
    OrderCheck,
    Portfolio,
    RiskLimits,
    RiskReport,
)


class RiskService:
    """Deterministic risk & paper-portfolio service (no LLM, no live trading)."""

    def __init__(
        self,
        *,
        market_service: MarketDataService | None = None,
        portfolio_path: Path = DEFAULT_PORTFOLIO_PATH,
        trades_log_path: Path = DEFAULT_TRADES_LOG_PATH,
        sensitivity_path: Path = DEFAULT_PRICE_SENSITIVITY_PATH,
        limits: RiskLimits | None = None,
    ) -> None:
        self._market = market_service or MarketDataService()
        self._portfolio_path = portfolio_path
        self._trades_log_path = trades_log_path
        self._sensitivity_path = sensitivity_path
        self._limits = limits or RiskLimits()
        self._bundle_cache: tuple[float, tuple] | None = None

    def _market_snapshot_bundle(
        self,
    ) -> tuple[dict[str, float], dict[str, FeatureSet], dict[str, list[PriceBar]], list[PriceBar], dict[str, float | None]]:
        now = time.monotonic()
        if self._bundle_cache is not None and (now - self._bundle_cache[0]) < 60.0:
            return self._bundle_cache[1]
        prices: dict[str, float] = {}
        features: dict[str, FeatureSet] = {}
        bars_by_ticker: dict[str, list[PriceBar]] = {}
        betas: dict[str, float | None] = {}
        bench_bars: list[PriceBar] = []

        for stock in get_universe():
            try:
                md = self._market.get_market_data(stock.ticker)
                if md.snapshot.bars:
                    prices[stock.ticker] = md.snapshot.bars[-1].close
                bars_by_ticker[stock.ticker] = md.snapshot.bars
                features[stock.ticker] = md.features
                betas[stock.ticker] = md.features.beta
                if not bench_bars and md.snapshot.benchmark_bars:
                    bench_bars = md.snapshot.benchmark_bars
            except Exception:
                continue
        bundle = (prices, features, bars_by_ticker, bench_bars, betas)
        self._bundle_cache = (now, bundle)
        return bundle

    def get_refreshed_portfolio(self) -> tuple[Portfolio, dict[str, float]]:
        prices, _, _, _, _ = self._market_snapshot_bundle()
        p = load_portfolio(self._portfolio_path)
        p = recompute_portfolio_weights(p, prices)
        save_portfolio(p, self._portfolio_path)
        return p, prices

    def build_risk_report(
        self,
        *,
        custom_stress: CustomStressRequest | None = None,
        auto_guard: bool = False,
        portfolio_override: Portfolio | None = None,
    ) -> RiskReport:
        prices, _, bars_by_ticker, bench_bars, betas = self._market_snapshot_bundle()
        p = portfolio_override or recompute_portfolio_weights(load_portfolio(self._portfolio_path), prices)
        metrics = compute_risk_metrics(p, bars_by_ticker, bench_bars, betas=betas)
        limit_status = evaluate_portfolio_limits(p, limits=self._limits)
        stress_results = run_stress_tests(
            p,
            metrics,
            betas,
            limits=self._limits,
            custom=custom_stress,
            sensitivity_path=self._sensitivity_path,
        )
        final_p, guard_prop, actions_taken = evaluate_drawdown_guard(
            p,
            stress_results,
            metrics,
            betas,
            limits=self._limits,
            auto_apply=auto_guard,
            portfolio_path=self._portfolio_path,
            trades_log_path=self._trades_log_path,
            sensitivity_path=self._sensitivity_path,
        )
        return RiskReport(
            portfolio=final_p,
            limits=self._limits,
            metrics=metrics,
            limit_status=limit_status,
            stress_results=stress_results,
            rebalance_proposal=guard_prop,
            actions_taken=actions_taken,
        )

    def check_paper_order(self, order: Order) -> OrderCheck:
        p, prices = self.get_refreshed_portfolio()
        return check_order(p, order, prices, limits=self._limits)

    def execute_paper_order(self, order: Order) -> tuple[OrderCheck, Portfolio]:
        p, prices = self.get_refreshed_portfolio()
        chk = check_order(p, order, prices, limits=self._limits)
        if not chk.approved or chk.adjusted_order is None:
            return chk, p
        adj = chk.adjusted_order
        updated, _ = apply_paper_order(
            p,
            adj,
            price=prices[adj.ticker],
            limits=self._limits,
            portfolio_path=self._portfolio_path,
            trades_log_path=self._trades_log_path,
            persist=True,
        )
        return chk, updated

    def rebalance_from_forecasts(
        self,
        forecasts: dict[str, float],
        *,
        use_forecasts: bool = True,
        apply: bool = False,
    ) -> tuple[AllocationProposal, RiskReport]:
        prices, features, _, _, _ = self._market_snapshot_bundle()
        p = recompute_portfolio_weights(load_portfolio(self._portfolio_path), prices)
        prop = propose_allocation(
            p,
            forecasts,
            features,
            prices,
            limits=self._limits,
            use_forecasts=use_forecasts,
        )
        actions: list[str] = []
        if apply and prop.trades:
            cur = p
            # Execute sells before buys to free cash
            ordered_trades = sorted(prop.trades, key=lambda o: 0 if o.side == "sell" else 1)
            for tr in ordered_trades:
                chk = check_order(cur, tr, prices, limits=self._limits)
                if chk.approved and chk.adjusted_order is not None:
                    adj = chk.adjusted_order
                    cur, fee = apply_paper_order(
                        cur,
                        adj,
                        price=prices[adj.ticker],
                        limits=self._limits,
                        portfolio_path=self._portfolio_path,
                        trades_log_path=self._trades_log_path,
                        persist=True,
                    )
                    actions.append(f"{adj.side.upper()} {adj.quantity} {adj.ticker} @ INR {prices[adj.ticker]:.2f} (fee INR {fee:.2f})")
            p = cur

        report = self.build_risk_report(portfolio_override=p)
        report.actions_taken.extend(actions)
        return prop, report

    def reset(self) -> Portfolio:
        return reset_portfolio(self._portfolio_path)

    def build_analysis_risk_block(
        self,
        *,
        ticker: str,
        forecasts: dict[str, float],
        scenario_forecasts: list[ScenarioForecast],
    ) -> dict:
        """Build AnalysisReport.risk_and_portfolio without auto-trading."""
        prices, features, bars_by_ticker, bench_bars, betas = self._market_snapshot_bundle()
        p = recompute_portfolio_weights(load_portfolio(self._portfolio_path), prices)
        prop = propose_allocation(p, forecasts, features, prices, limits=self._limits, use_forecasts=True)
        target_w = prop.target_weights.get(ticker, 0.0)

        stock = get_universe_stock(ticker)
        sector = stock.sector if stock else "Unknown"
        sector_after = round(
            sum(
                prop.target_weights.get(s.ticker, 0.0)
                for s in get_universe()
                if s.sector == sector
            ),
            2,
        )

        metrics = compute_risk_metrics(p, bars_by_ticker, bench_bars, betas=betas)
        limit_status = evaluate_portfolio_limits(p, limits=self._limits)
        stress_results = run_stress_tests(
            p,
            metrics,
            betas,
            limits=self._limits,
            sensitivity_path=self._sensitivity_path,
        )
        _, guard_prop, _ = evaluate_drawdown_guard(
            p,
            stress_results,
            metrics,
            betas,
            limits=self._limits,
            auto_apply=False,
            sensitivity_path=self._sensitivity_path,
        )

        scenario_impacts: list[dict] = []
        for sc in scenario_forecasts:
            if sc.quantitative and sc.scenario_type == "policy_rate_shock":
                bps = _extract_bps(sc.scenario_text) or 50
                direction = _detect_direction(sc.scenario_text)
                signed_bps = -bps if direction == "cut" else bps
                custom_res = run_stress_tests(
                    p,
                    metrics,
                    betas,
                    limits=self._limits,
                    custom=CustomStressRequest(market_pct=0.0, rate_bps=signed_bps),
                    sensitivity_path=self._sensitivity_path,
                )
                matched = next((r for r in custom_res if r.scenario_id == "custom"), None)
                if matched:
                    scenario_impacts.append(
                        {
                            "scenario_text": sc.scenario_text,
                            "rate_bps": signed_bps,
                            "portfolio_value_before_inr": p.total_value,
                            "portfolio_pnl_pct": matched.portfolio_pnl_pct,
                            "portfolio_pnl_inr": matched.portfolio_pnl_inr,
                            "portfolio_value_after_inr": round(p.total_value + matched.portfolio_pnl_inr, 2),
                            "breaches_limit": matched.breaches_limit,
                            "auto_trade_executed": False,
                        }
                    )

        risk_notes = [
            "Paper trading only — no auto-trades executed.",
            f"Proposed target weight for {ticker}: {target_w:.2f}% (cap {self._limits.max_position_pct:.1f}%).",
            f"Projected {sector} sector exposure after proposal: {sector_after:.2f}% (cap {self._limits.max_sector_pct:.1f}%).",
        ]
        if not p.holdings:
            risk_notes.append("Current paper portfolio is 100% cash (INR 10,00,000); stress impact on current holdings is 0.0%.")

        return {
            "paper_trading_only": True,
            "current_portfolio": p.model_dump(),
            "proposed_target_weight_pct": target_w,
            "within_limits": all(ls.compliant for ls in limit_status) and target_w <= self._limits.max_position_pct and sector_after <= self._limits.max_sector_pct,
            "limit_status": [ls.model_dump() for ls in limit_status],
            "sector_exposure_after_pct": sector_after,
            "stress_results": [sr.model_dump() for sr in stress_results],
            "guard_status": guard_prop.model_dump(),
            "scenario_stress_impacts": scenario_impacts,
            "risk_notes": risk_notes,
        }
