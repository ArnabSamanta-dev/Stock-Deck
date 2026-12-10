"""Deterministic order limit checker: position cap, sector cap, min cash, no shorting, whole shares."""

from __future__ import annotations

import math

from app.data.universe import get_universe_stock
from app.schemas.risk import LimitStatus, Order, OrderCheck, Portfolio, RiskLimits


def _sector_for_ticker(ticker: str, sector_map: dict[str, str] | None = None) -> str:
    if sector_map and ticker in sector_map:
        return sector_map[ticker]
    stock = get_universe_stock(ticker)
    return stock.sector if stock else "Unknown"


def evaluate_portfolio_limits(
    portfolio: Portfolio,
    limits: RiskLimits | None = None,
    sector_map: dict[str, str] | None = None,
) -> list[LimitStatus]:
    """Evaluate current portfolio compliance against position, sector, and cash limits."""
    lim = limits or RiskLimits()
    total = portfolio.total_value if portfolio.total_value > 0 else 1.0
    max_pos_w = max((h.weight_pct for h in portfolio.holdings), default=0.0)
    sector_weights: dict[str, float] = {}
    for h in portfolio.holdings:
        sec = _sector_for_ticker(h.ticker, sector_map)
        sector_weights[sec] = sector_weights.get(sec, 0.0) + h.weight_pct
    max_sec_w = max(sector_weights.values(), default=0.0)
    cash_pct = round((portfolio.cash / total) * 100.0, 2)

    return [
        LimitStatus(
            limit_name="max_position_pct",
            limit_value=lim.max_position_pct,
            current_value=round(max_pos_w, 2),
            compliant=max_pos_w <= lim.max_position_pct + 1e-6,
            detail=f"Largest single position is {max_pos_w:.2f}% (cap {lim.max_position_pct:.1f}%).",
        ),
        LimitStatus(
            limit_name="max_sector_pct",
            limit_value=lim.max_sector_pct,
            current_value=round(max_sec_w, 2),
            compliant=max_sec_w <= lim.max_sector_pct + 1e-6,
            detail=f"Largest sector exposure is {max_sec_w:.2f}% (cap {lim.max_sector_pct:.1f}%).",
        ),
        LimitStatus(
            limit_name="min_cash_pct",
            limit_value=lim.min_cash_pct,
            current_value=cash_pct,
            compliant=cash_pct >= lim.min_cash_pct - 1e-6,
            detail=f"Cash buffer is {cash_pct:.2f}% (floor {lim.min_cash_pct:.1f}%).",
        ),
    ]


def check_order(
    portfolio: Portfolio,
    order: Order,
    prices: dict[str, float],
    limits: RiskLimits | None = None,
    sector_map: dict[str, str] | None = None,
) -> OrderCheck:
    """Validate and optionally trim a paper order to the largest compliant whole-share size."""
    lim = limits or RiskLimits()
    price = prices.get(order.ticker)
    if price is None or price <= 0:
        return OrderCheck(
            approved=False,
            violations=["price_unavailable"],
            messages=[f"Price unavailable for {order.ticker}; cannot execute paper order."],
        )

    if order.quantity is not None:
        req_qty = int(order.quantity)
    elif order.amount_inr is not None:
        req_qty = int(math.floor(order.amount_inr / price))
    else:
        return OrderCheck(
            approved=False,
            violations=["invalid_order"],
            messages=["Order must specify whole-share quantity or amount_inr."],
        )

    if req_qty <= 0:
        return OrderCheck(
            approved=False,
            violations=["whole_shares_only"],
            messages=[f"Order amount is below 1 whole share of {order.ticker} (INR {price:.2f})."],
        )

    holdings_map = {h.ticker: h for h in portfolio.holdings}
    current_qty = holdings_map[order.ticker].quantity if order.ticker in holdings_map else 0
    fee_rate = lim.transaction_cost_pct / 100.0

    if order.side == "sell":
        if current_qty <= 0:
            return OrderCheck(
                approved=False,
                violations=["no_shorting"],
                messages=[f"Short selling is prohibited: you hold 0 shares of {order.ticker}."],
            )
        if req_qty > current_qty:
            proceeds = round(current_qty * price, 2)
            fee = round(proceeds * fee_rate, 2)
            return OrderCheck(
                approved=True,
                adjusted_order=Order(ticker=order.ticker, side="sell", quantity=current_qty),
                estimated_cost_inr=proceeds,
                estimated_fee_inr=fee,
                violations=["no_shorting"],
                messages=[
                    f"Cannot sell {req_qty} shares of {order.ticker} (shorting prohibited); "
                    f"trimmed to full holding of {current_qty} shares."
                ],
            )
        proceeds = round(req_qty * price, 2)
        fee = round(proceeds * fee_rate, 2)
        return OrderCheck(
            approved=True,
            adjusted_order=Order(ticker=order.ticker, side="sell", quantity=req_qty),
            estimated_cost_inr=proceeds,
            estimated_fee_inr=fee,
            messages=[f"Sell order for {req_qty} shares of {order.ticker} approved."],
        )

    # Buy order checks
    total = portfolio.total_value if portfolio.total_value > 0 else portfolio.cash
    target_sector = _sector_for_ticker(order.ticker, sector_map)
    current_pos_val = current_qty * price
    current_sec_val = sum(
        h.quantity * prices.get(h.ticker, h.current_price)
        for h in portfolio.holdings
        if _sector_for_ticker(h.ticker, sector_map) == target_sector
    )

    max_pos_val = total * (lim.max_position_pct / 100.0)
    max_sec_val = total * (lim.max_sector_pct / 100.0)
    min_cash_val = total * (lim.min_cash_pct / 100.0)

    max_qty_pos = max(0, int(math.floor((max_pos_val - current_pos_val) / price)))
    max_qty_sec = max(0, int(math.floor((max_sec_val - current_sec_val) / price)))
    max_qty_cash = max(0, int(math.floor((portfolio.cash - min_cash_val) / (price * (1.0 + fee_rate)))))

    allowed_qty = min(req_qty, max_qty_pos, max_qty_sec, max_qty_cash)
    violations: list[str] = []
    messages: list[str] = []

    req_pos_pct = ((current_pos_val + req_qty * price) / total) * 100.0 if total > 0 else 0.0
    req_sec_pct = ((current_sec_val + req_qty * price) / total) * 100.0 if total > 0 else 0.0
    if req_qty > max_qty_pos:
        violations.append("max_position_pct")
    if req_qty > max_qty_sec:
        violations.append("max_sector_pct")
    if req_qty > max_qty_cash:
        violations.append("min_cash_pct")

    if allowed_qty <= 0:
        messages.append(
            f"Order for {req_qty} shares of {order.ticker} rejected: violates {', '.join(violations)} "
            f"(0 compliant whole shares available)."
        )
        return OrderCheck(
            approved=False,
            adjusted_order=None,
            violations=violations,
            messages=messages,
        )

    final_pos_pct = ((current_pos_val + allowed_qty * price) / total) * 100.0 if total > 0 else 0.0
    if allowed_qty < req_qty:
        if "max_position_pct" in violations:
            messages.append(
                f"Buying {req_pos_pct:.1f}% of {order.ticker} would exceed the "
                f"{lim.max_position_pct:.1f}% position cap; trimmed to {final_pos_pct:.1f}% ({allowed_qty} shares)."
            )
        if "max_sector_pct" in violations:
            final_sec_pct = ((current_sec_val + allowed_qty * price) / total) * 100.0
            messages.append(
                f"Buying {req_sec_pct:.1f}% in {target_sector} would exceed the "
                f"{lim.max_sector_pct:.1f}% sector cap; trimmed to {final_sec_pct:.1f}% ({allowed_qty} shares)."
            )
        if "min_cash_pct" in violations:
            messages.append(
                f"Order would breach the {lim.min_cash_pct:.1f}% minimum cash reserve; "
                f"trimmed to {allowed_qty} shares."
            )
    else:
        messages.append(
            f"Buy order for {allowed_qty} shares of {order.ticker} ({final_pos_pct:.1f}% weight) approved."
        )

    cost = round(allowed_qty * price, 2)
    fee = round(cost * fee_rate, 2)
    return OrderCheck(
        approved=True,
        adjusted_order=Order(ticker=order.ticker, side="buy", quantity=allowed_qty),
        estimated_cost_inr=cost,
        estimated_fee_inr=fee,
        violations=violations,
        messages=messages,
    )
