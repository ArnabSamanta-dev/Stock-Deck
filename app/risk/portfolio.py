"""Paper-trading-only portfolio persistence and execution (INR 10,00,000 starting capital)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.data.universe import get_universe_stock
from app.schemas.risk import Holding, Order, Portfolio, RiskLimits

DEFAULT_PORTFOLIO_PATH = Path("data/paper_portfolio.json")
DEFAULT_TRADES_LOG_PATH = Path("data/ledger/paper_trades.jsonl")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_portfolio() -> Portfolio:
    return Portfolio(
        portfolio_id="paper-default",
        base_currency="INR",
        starting_capital=1_000_000.0,
        cash=1_000_000.0,
        holdings=[],
        total_value=1_000_000.0,
        as_of=_now_iso(),
        price_basis="unadjusted close",
        paper_trading_only=True,
    )


def recompute_portfolio_weights(portfolio: Portfolio, prices: dict[str, float] | None = None) -> Portfolio:
    """Recompute market_value, total_value, and weight_pct from current prices."""
    updated_holdings: list[Holding] = []
    holdings_value = 0.0
    for h in portfolio.holdings:
        if h.quantity <= 0:
            continue
        px = prices.get(h.ticker, h.current_price) if prices else h.current_price
        mv = round(h.quantity * px, 2)
        holdings_value += mv
        updated_holdings.append(
            Holding(
                ticker=h.ticker,
                sector=h.sector,
                quantity=h.quantity,
                avg_price=h.avg_price,
                current_price=px,
                market_value=mv,
                weight_pct=0.0,
            )
        )

    total = round(portfolio.cash + holdings_value, 2)
    for h in updated_holdings:
        h.weight_pct = round((h.market_value / total) * 100.0, 2) if total > 0 else 0.0

    return Portfolio(
        portfolio_id=portfolio.portfolio_id,
        base_currency=portfolio.base_currency,
        starting_capital=portfolio.starting_capital,
        cash=round(portfolio.cash, 2),
        holdings=updated_holdings,
        total_value=total,
        as_of=_now_iso(),
        price_basis="unadjusted close",
        paper_trading_only=True,
    )


def load_portfolio(path: Path = DEFAULT_PORTFOLIO_PATH) -> Portfolio:
    if not path.exists():
        p = default_portfolio()
        save_portfolio(p, path)
        return p
    return Portfolio.model_validate_json(path.read_text(encoding="utf-8"))


def save_portfolio(portfolio: Portfolio, path: Path = DEFAULT_PORTFOLIO_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(portfolio.model_dump_json(indent=2), encoding="utf-8")
    return path


def reset_portfolio(path: Path = DEFAULT_PORTFOLIO_PATH) -> Portfolio:
    p = default_portfolio()
    save_portfolio(p, path)
    return p


def append_paper_trade_log(
    entry: dict,
    log_path: Path = DEFAULT_TRADES_LOG_PATH,
) -> Path:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": _now_iso(), "paper_trading_only": True, **entry}
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return log_path


def apply_paper_order(
    portfolio: Portfolio,
    order: Order,
    price: float,
    limits: RiskLimits | None = None,
    *,
    portfolio_path: Path = DEFAULT_PORTFOLIO_PATH,
    trades_log_path: Path = DEFAULT_TRADES_LOG_PATH,
    persist: bool = True,
) -> tuple[Portfolio, float]:
    """Execute a compliant whole-share paper order with 0.1% transaction cost."""
    lim = limits or RiskLimits()
    qty = int(order.quantity or 0)
    if qty <= 0:
        raise ValueError("Paper order quantity must be >= 1.")

    stock = get_universe_stock(order.ticker)
    sector = stock.sector if stock else "Unknown"
    notional = qty * price
    fee = round(notional * (lim.transaction_cost_pct / 100.0), 2)

    holdings_map = {h.ticker: h.model_copy() for h in portfolio.holdings}
    cash = portfolio.cash

    if order.side == "buy":
        total_outlay = notional + fee
        if total_outlay > cash + 1e-6:
            raise ValueError(f"Insufficient paper cash: need {total_outlay:.2f}, have {cash:.2f}.")
        cash = round(cash - total_outlay, 2)
        if order.ticker in holdings_map:
            existing = holdings_map[order.ticker]
            new_qty = existing.quantity + qty
            new_avg = round(((existing.quantity * existing.avg_price) + notional) / new_qty, 2)
            existing.quantity = new_qty
            existing.avg_price = new_avg
            existing.current_price = price
        else:
            holdings_map[order.ticker] = Holding(
                ticker=order.ticker,
                sector=sector,
                quantity=qty,
                avg_price=price,
                current_price=price,
                market_value=round(notional, 2),
                weight_pct=0.0,
            )
    else:
        if order.ticker not in holdings_map or holdings_map[order.ticker].quantity < qty:
            raise ValueError(f"Short selling is not permitted: insufficient shares of {order.ticker}.")
        existing = holdings_map[order.ticker]
        existing.quantity -= qty
        existing.current_price = price
        cash = round(cash + notional - fee, 2)
        if existing.quantity == 0:
            del holdings_map[order.ticker]

    updated = Portfolio(
        portfolio_id=portfolio.portfolio_id,
        base_currency=portfolio.base_currency,
        starting_capital=portfolio.starting_capital,
        cash=cash,
        holdings=list(holdings_map.values()),
        total_value=portfolio.total_value,
        as_of=_now_iso(),
        price_basis="unadjusted close",
        paper_trading_only=True,
    )
    updated = recompute_portfolio_weights(updated, {order.ticker: price})
    if persist:
        save_portfolio(updated, portfolio_path)
        append_paper_trade_log(
            {
                "action": "paper_order",
                "ticker": order.ticker,
                "side": order.side,
                "quantity": qty,
                "price": price,
                "fee_inr": fee,
            },
            trades_log_path,
        )
    return updated, fee
