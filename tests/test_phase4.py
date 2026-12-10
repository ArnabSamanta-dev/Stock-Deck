"""Phase 3b + Phase 4 tests: direction band, reason codes, rounding, and deterministic risk engine."""

from __future__ import annotations

import ast
from pathlib import Path

from app.agents.debaters import validate_statement_against_facts
from app.analysis.forecast import direction_from_probability, load_calibration_notes
from app.risk.allocator import propose_allocation
from app.risk.guard import evaluate_drawdown_guard
from app.risk.limits import check_order
from app.risk.metrics import compute_risk_metrics
from app.risk.portfolio import apply_paper_order, default_portfolio, reset_portfolio
from app.risk.stress import run_stress_tests
from app.schemas.analysis import Fact
from app.schemas.market import FeatureSet, PriceBar
from app.schemas.risk import Holding, Order, Portfolio, RiskLimits


def test_direction_band_and_labels():
    assert direction_from_probability(0.54) == ("neutral", "No meaningful edge (neutral)")
    assert direction_from_probability(0.55) == ("outperform", "Slight outperform tilt")
    assert direction_from_probability(0.62) == ("outperform", "Outperform tilt")
    assert direction_from_probability(0.45) == ("underperform", "Slight underperform tilt")
    assert direction_from_probability(0.38) == ("underperform", "Underperform tilt")


def test_calibration_notes_missing_vs_present(tmp_path: Path):
    missing = tmp_path / "missing.json"
    assert load_calibration_notes(missing) == "no backtest available"
    present = tmp_path / "quant_latest.json"
    present.write_text('{"n": 132, "hit_rate": 0.4545, "quant_brier": 0.2598, "baseline_brier": 0.25}', encoding="utf-8")
    note = load_calibration_notes(present)
    assert "has not shown predictive edge" in note
    assert "132" in note


def test_tolerant_numeric_rounding_and_crore_billion():
    fmap = {
        "m1": Fact(
            fact_id="m1",
            text="HDFCBANK.NS 4-week return is +8.56% and standalone profit stood at Rs 19,510 crore.",
            publisher="NSE",
            tier="tier1_official",
            source_type="market_data",
            url="local://test",
            retrieved_at="2026-12-10T00:00:00Z",
        )
    }
    ok1, _, _ = validate_statement_against_facts("4-week return was 8.6 per cent.", ["m1"], fmap)
    assert ok1
    ok2, _, _ = validate_statement_against_facts("Net profit reached 195.1 billion.", ["m1"], fmap)
    assert ok2
    bad, _, reason = validate_statement_against_facts("4-week return was 42.0%.", ["m1"], fmap)
    assert not bad and "not_in_cited_facts" in reason


def test_position_cap_sector_cap_cash_no_short_and_fees(tmp_path: Path):
    p = default_portfolio()
    prices = {"HDFCBANK.NS": 1000.0, "ICICIBANK.NS": 1000.0}
    limits = RiskLimits(max_position_pct=25.0, max_sector_pct=40.0, min_cash_pct=10.0, transaction_cost_pct=0.1)

    # Oversized buy (600 shares = 60%) -> trimmed to 250 shares (25%)
    chk = check_order(p, Order(ticker="HDFCBANK.NS", side="buy", quantity=600), prices, limits=limits)
    assert chk.approved
    assert chk.adjusted_order is not None
    assert chk.adjusted_order.quantity == 250
    assert "max_position_pct" in chk.violations

    # Short sell rejected
    short_chk = check_order(p, Order(ticker="HDFCBANK.NS", side="sell", quantity=10), prices, limits=limits)
    assert not short_chk.approved
    assert "no_shorting" in short_chk.violations

    # Execute 250 HDFCBANK (25% Banking)
    p1, fee1 = apply_paper_order(
        p, chk.adjusted_order, price=1000.0, limits=limits,
        portfolio_path=tmp_path / "p.json", trades_log_path=tmp_path / "t.jsonl", persist=True
    )
    assert fee1 == 250.0  # 0.1% of 250,000
    assert p1.holdings[0].quantity == 250

    # Synthetic same-sector ticker (ICICIBANK.NS in Banking): 25% already held -> max 15% more (~149-150 shares)
    sec_map = {"HDFCBANK.NS": "Banking", "ICICIBANK.NS": "Banking"}
    chk_sec = check_order(
        p1, Order(ticker="ICICIBANK.NS", side="buy", quantity=250), prices, limits=limits, sector_map=sec_map
    )
    assert chk_sec.approved
    assert chk_sec.adjusted_order is not None
    assert chk_sec.adjusted_order.quantity <= 150
    assert "max_sector_pct" in chk_sec.violations

    # Reset restores 1,000,000 cash
    reset_p = reset_portfolio(tmp_path / "p.json")
    assert reset_p.cash == 1_000_000.0
    assert reset_p.holdings == []


def test_allocator_caps_and_tilt_strength():
    p = default_portfolio()
    prices = {"RELIANCE.NS": 1300.0, "HDFCBANK.NS": 866.5, "TCS.NS": 3200.0, "SUNPHARMA.NS": 1800.0}
    feats = {
        t: FeatureSet(ticker=t, benchmark="^NSEI", bar_count=200, annualized_volatility_pct=20.0)
        for t in prices
    }
    neutral_prop = propose_allocation(p, {t: 0.50 for t in prices}, feats, prices, use_forecasts=True)
    tilted_prop = propose_allocation(
        p,
        {"HDFCBANK.NS": 0.65, "TCS.NS": 0.55, "RELIANCE.NS": 0.45, "SUNPHARMA.NS": 0.35},
        feats,
        prices,
        use_forecasts=True,
    )
    assert sum(neutral_prop.target_weights.values()) <= 90.5
    assert all(w <= 25.0 for w in tilted_prop.target_weights.values())
    assert tilted_prop.target_weights["HDFCBANK.NS"] >= neutral_prop.target_weights["HDFCBANK.NS"]
    assert tilted_prop.target_weights["SUNPHARMA.NS"] <= neutral_prop.target_weights["SUNPHARMA.NS"]


def test_stress_hand_computed_and_drawdown_guard(tmp_path: Path):
    # Tiny synthetic portfolio: 50% HDFCBANK (beta=1.2) + 50% cash => Nifty -10% => -6.0% (no breach)
    # 90% HDFCBANK (beta=1.2) + 10% cash => Nifty -10% => -10.8% (breaches -8.0%!)
    p = Portfolio(
        cash=100_000.0,
        total_value=1_000_000.0,
        as_of="2026-12-10T00:00:00Z",
        holdings=[
            Holding(
                ticker="HDFCBANK.NS",
                sector="Banking",
                quantity=900,
                avg_price=1000.0,
                current_price=1000.0,
                market_value=900_000.0,
                weight_pct=90.0,
            )
        ],
    )
    metrics = compute_risk_metrics(default_portfolio(), {})
    stress = run_stress_tests(p, metrics, {"HDFCBANK.NS": 1.2})
    mkt = next(s for s in stress if s.scenario_id == "market_minus_10")
    assert mkt.portfolio_pnl_pct == -10.8
    assert mkt.breaches_limit is True

    final_p, prop, actions = evaluate_drawdown_guard(
        p, stress, metrics, {"HDFCBANK.NS": 1.2}, auto_apply=True,
        portfolio_path=tmp_path / "gp.json", trades_log_path=tmp_path / "gt.jsonl",
    )
    assert prop.triggered_by_stress is True
    assert len(prop.actions) == 1
    assert len(actions) == 1
    assert final_p.cash > 100_000.0


def test_metrics_synthetic_series_and_cash_only():
    cash_m = compute_risk_metrics(default_portfolio(), {})
    assert cash_m.cash_pct == 100.0
    assert cash_m.var_95_1d == 0.0

    # Synthetic 30-day series
    bars = [
        PriceBar(date=f"2026-11-{d:02d}", open=100.0, high=101.0, low=99.0, close=100.0 * (0.99 if d % 5 == 0 else 1.005), volume=1000)
        for d in range(1, 31)
    ]
    p = Portfolio(
        cash=500_000.0,
        total_value=1_000_000.0,
        as_of="2026-12-10T00:00:00Z",
        holdings=[
            Holding(
                ticker="HDFCBANK.NS",
                sector="Banking",
                quantity=5000,
                avg_price=100.0,
                current_price=100.0,
                market_value=500_000.0,
                weight_pct=50.0,
            )
        ],
    )
    m = compute_risk_metrics(p, {"HDFCBANK.NS": bars}, benchmark_bars=bars)
    assert m.volatility_annualized is not None and m.volatility_annualized > 0
    assert m.var_95_1d is not None and m.cvar_95_1d is not None
    assert m.cvar_95_1d <= m.var_95_1d


def test_no_broker_or_network_imports_in_risk_module():
    forbidden = {"httpx", "requests", "urllib", "aiohttp", "kiteconnect", "upstox", "zerodha", "angelone"}
    for path in Path("app/risk").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"Forbidden import in {path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"Forbidden import in {path}: {node.module}"
