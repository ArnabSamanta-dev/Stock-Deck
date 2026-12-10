import { useState } from 'react'
import { Activity, RefreshCw, RotateCcw, Shield, TrendingDown } from 'lucide-react'
import { api } from '../api'

export function PortfolioRiskPanel({ riskReport, onRefresh, analysisRiskBlock }) {
  const [proposal, setProposal] = useState(null)
  const [orderTicker, setOrderTicker] = useState('HDFCBANK.NS')
  const [orderSide, setOrderSide] = useState('buy')
  const [orderQty, setOrderQty] = useState(50)
  const [orderResult, setOrderResult] = useState(null)
  const [customMkt, setCustomMkt] = useState(-10)
  const [customBps, setCustomBps] = useState(50)
  const [busy, setBusy] = useState(false)
  const [errMsg, setErrMsg] = useState('')

  const runAction = async (fn) => {
    setBusy(true)
    setErrMsg('')
    try {
      await fn()
    } catch (e) {
      setErrMsg(e.message)
    } finally {
      setBusy(false)
    }
  }

  if (!riskReport) return null
  const { portfolio, limits, metrics, limit_status, stress_results, rebalance_proposal, disclosures } = riskReport

  return (
    <div className="space-y-6">
      {errMsg && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs font-medium text-rose-800">
          {errMsg}
        </div>
      )}

      {/* Portfolio Header & Controls */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="flex items-center gap-2 text-lg font-bold text-slate-900">
              <Shield className="h-5 w-5 text-emerald-600" aria-hidden="true" />
              Deterministic Risk Engine & Paper Portfolio (INR 10,00,000)
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              Whole shares only · No shorting · 0.1% paper fee · Caps: {limits.max_position_pct}% position /{' '}
              {limits.max_sector_pct}% sector / {limits.max_drawdown_pct}% stress / {limits.min_cash_pct}% min cash
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => runAction(() => onRefresh())}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Refresh
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  const res = await api.rebalancePortfolio({ use_forecasts: true, apply: false })
                  setProposal(res.proposal)
                })
              }
              className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
            >
              Propose Rebalance (Forecasts)
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  const res = await api.rebalancePortfolio({ use_forecasts: false, apply: false })
                  setProposal(res.proposal)
                })
              }
              className="rounded-lg border border-slate-300 bg-slate-50 px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              Inverse-Vol Baseline
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  const res = await api.rebalancePortfolio({ use_forecasts: true, apply: true })
                  setProposal(res.proposal)
                  await onRefresh(res.risk_report)
                })
              }
              className="rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
            >
              Apply Paper Rebalance
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  await api.resetPortfolio()
                  setProposal(null)
                  setOrderResult(null)
                  await onRefresh()
                })
              }
              className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Reset INR 10L
            </button>
          </div>
        </div>

        {/* Summary KPIs */}
        <div className="mt-5 grid gap-4 sm:grid-cols-4">
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
            <div className="text-xs font-medium text-slate-500">Total Paper Value</div>
            <div className="mt-1 text-lg font-bold text-slate-900">
              INR {portfolio.total_value.toLocaleString('en-IN')}
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
            <div className="text-xs font-medium text-slate-500">Paper Cash ({metrics.cash_pct}%)</div>
            <div className="mt-1 text-lg font-bold text-emerald-700">
              INR {portfolio.cash.toLocaleString('en-IN')}
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
            <div className="text-xs font-medium text-slate-500">Ann. Volatility / Beta</div>
            <div className="mt-1 text-lg font-bold text-slate-900">
              {metrics.volatility_annualized ?? '—'}% / {metrics.beta ?? '—'}
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
            <div className="text-xs font-medium text-slate-500">95% 1D / 4W Hist VaR</div>
            <div className="mt-1 text-lg font-bold text-amber-700">
              {metrics.var_95_1d ?? '—'}% / {metrics.var_95_4w ?? '—'}%
            </div>
          </div>
        </div>

        {/* Capital Allocation Progress Bar */}
        {(() => {
          const holdingColors = ['bg-indigo-500', 'bg-sky-500', 'bg-violet-500', 'bg-amber-500', 'bg-teal-500']
          const cashPct = Math.max(0, Math.min(100, metrics.cash_pct ?? 0))
          return (
            <div className="mt-5 rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-semibold text-slate-700">Capital Allocation</span>
                <span className="text-[11px] text-slate-500">
                  {limits.max_position_pct}% single-stock cap · {limits.min_cash_pct}% min cash floor
                </span>
              </div>
              <div
                role="progressbar"
                aria-label="Capital allocation breakdown"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(100 - cashPct)}
                className="flex h-2.5 w-full overflow-hidden rounded-full bg-slate-200"
              >
                <div
                  className="bg-emerald-500 transition-all"
                  style={{ width: `${cashPct}%` }}
                  title={`Cash: ${cashPct.toFixed(1)}%`}
                />
                {portfolio.holdings.map((h, i) => (
                  <div
                    key={h.ticker}
                    className={`${holdingColors[i % holdingColors.length]} transition-all`}
                    style={{ width: `${Math.max(0, Math.min(100, h.weight_pct))}%` }}
                    title={`${h.ticker}: ${h.weight_pct.toFixed(1)}%`}
                  />
                ))}
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-slate-600">
                <span className="inline-flex items-center gap-1.5 font-medium">
                  <span className="h-2 w-2 rounded-full bg-emerald-500" />
                  Cash {cashPct.toFixed(1)}%
                </span>
                {portfolio.holdings.map((h, i) => (
                  <span key={h.ticker} className="inline-flex items-center gap-1.5 font-medium">
                    <span className={`h-2 w-2 rounded-full ${holdingColors[i % holdingColors.length]}`} />
                    {h.ticker.replace('.NS', '')} {h.weight_pct.toFixed(1)}%
                  </span>
                ))}
              </div>
            </div>
          )
        })()}

        {/* Holdings Table */}
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-slate-600">
              <tr>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Ticker</th>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Sector</th>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Qty</th>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Avg Price</th>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Current</th>
                <th scope="col" className="py-2.5 pr-4 font-semibold">Market Value</th>
                <th scope="col" className="py-2.5 font-semibold">Weight %</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-slate-800">
              {portfolio.holdings.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-4 text-center text-slate-500">
                    100% cash paper portfolio. Use "Apply Paper Rebalance" or place a paper order below.
                  </td>
                </tr>
              ) : (
                portfolio.holdings.map((h) => (
                  <tr key={h.ticker}>
                    <td className="py-2.5 pr-4 font-mono font-semibold text-slate-900">{h.ticker}</td>
                    <td className="py-2.5 pr-4 text-slate-600">{h.sector}</td>
                    <td className="py-2.5 pr-4 font-mono">{h.quantity}</td>
                    <td className="py-2.5 pr-4 font-mono">{h.avg_price.toFixed(2)}</td>
                    <td className="py-2.5 pr-4 font-mono">{h.current_price.toFixed(2)}</td>
                    <td className="py-2.5 pr-4 font-mono">INR {h.market_value.toLocaleString('en-IN')}</td>
                    <td className="py-2.5 font-mono font-semibold">{h.weight_pct}%</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Allocation Proposal */}
      {proposal && (
        <section className="rounded-2xl border border-indigo-200 bg-indigo-50/50 p-5 text-xs shadow-xs">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <span className="font-bold text-indigo-950">{proposal.label}</span>
            <span className="font-mono font-semibold text-indigo-700">Target Cash: {proposal.target_cash_pct}%</span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {proposal.items.map((it) => (
              <div key={it.ticker} className="rounded-xl border border-indigo-200 bg-white p-3.5">
                <div className="flex justify-between font-bold text-slate-900">
                  <span>{it.ticker}</span>
                  <span>{it.target_weight_pct}%</span>
                </div>
                <div className="mt-1 text-[11px] font-medium text-slate-500">
                  Tilt: {it.tilt_factor}x · Delta: {it.shares_delta >= 0 ? `+${it.shares_delta}` : it.shares_delta} shares
                </div>
                <div className="mt-1.5 text-[11px] leading-relaxed text-slate-700">{it.explanation}</div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Order Checker + Stress Tests */}
      <div className="grid gap-5 lg:grid-cols-12">
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs lg:col-span-5">
          <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-700">
            <Activity className="h-4 w-4 text-sky-600" aria-hidden="true" />
            Paper Order Limit Checker & Execution
          </h3>
          <div className="grid grid-cols-3 gap-2.5 text-xs">
            <div>
              <label htmlFor="order-ticker" className="sr-only">Order ticker</label>
              <select
                id="order-ticker"
                value={orderTicker}
                onChange={(e) => setOrderTicker(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 font-medium text-slate-900"
              >
                <option value="RELIANCE.NS">RELIANCE.NS</option>
                <option value="HDFCBANK.NS">HDFCBANK.NS</option>
                <option value="TCS.NS">TCS.NS</option>
                <option value="SUNPHARMA.NS">SUNPHARMA.NS</option>
              </select>
            </div>
            <div>
              <label htmlFor="order-side" className="sr-only">Order side</label>
              <select
                id="order-side"
                value={orderSide}
                onChange={(e) => setOrderSide(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 font-medium text-slate-900"
              >
                <option value="buy">BUY</option>
                <option value="sell">SELL</option>
              </select>
            </div>
            <div>
              <label htmlFor="order-qty" className="sr-only">Share quantity</label>
              <input
                id="order-qty"
                type="number"
                min={1}
                value={orderQty}
                onChange={(e) => setOrderQty(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-slate-900"
              />
            </div>
          </div>
          <div className="mt-3 flex gap-2.5">
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  const chk = await api.checkOrder({ ticker: orderTicker, side: orderSide, quantity: orderQty })
                  setOrderResult({ mode: 'check', check: chk })
                })
              }
              className="flex-1 rounded-lg border border-slate-300 bg-slate-50 py-2 text-xs font-semibold text-slate-800 hover:bg-slate-100"
            >
              Check Limits
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runAction(async () => {
                  const res = await api.executeOrder({ ticker: orderTicker, side: orderSide, quantity: orderQty })
                  setOrderResult({ mode: 'order', check: res.check })
                  await onRefresh()
                })
              }
              className="flex-1 rounded-lg bg-sky-600 py-2 text-xs font-semibold text-white hover:bg-sky-700"
            >
              Execute Paper Order
            </button>
          </div>

          {orderResult && (
            <div aria-live="polite" className="mt-3 rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs">
              <div className="font-bold text-slate-900">
                {orderResult.check.approved ? 'Approved' : 'Rejected'}
                {orderResult.check.adjusted_order && ` (${orderResult.check.adjusted_order.quantity} shares)`}
              </div>
              {orderResult.check.messages.map((m, i) => (
                <div key={i} className="mt-1 text-slate-700">{m}</div>
              ))}
            </div>
          )}

          <div className="mt-4 space-y-1.5 text-xs">
            {limit_status.map((ls) => (
              <div key={ls.limit_name} className="flex items-center justify-between text-slate-600">
                <span>{ls.detail}</span>
                <span className={`font-semibold ${ls.compliant ? 'text-emerald-700' : 'text-rose-700'}`}>
                  {ls.compliant ? 'OK' : 'BREACH'}
                </span>
              </div>
            ))}
          </div>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs lg:col-span-7">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-700">
              <TrendingDown className="h-4 w-4 text-rose-600" aria-hidden="true" />
              Deterministic Stress Tests & Drawdown Guard
            </h3>
            <div className="flex items-center gap-2 text-xs">
              <label htmlFor="stress-mkt-pct" className="sr-only">Market shock percentage</label>
              <input
                id="stress-mkt-pct"
                type="number"
                value={customMkt}
                onChange={(e) => setCustomMkt(Number(e.target.value))}
                className="w-16 rounded-lg border border-slate-300 bg-white px-2 py-1 text-slate-900"
                title="Market %"
              />
              <span className="text-slate-600">% mkt</span>
              <label htmlFor="stress-rate-bps" className="sr-only">Interest rate shock in basis points</label>
              <input
                id="stress-rate-bps"
                type="number"
                value={customBps}
                onChange={(e) => setCustomBps(Number(e.target.value))}
                className="w-16 rounded-lg border border-slate-300 bg-white px-2 py-1 text-slate-900"
                title="Rate bps"
              />
              <span className="text-slate-600">bps</span>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  runAction(async () => {
                    const rep = await api.stressPortfolio({
                      market_pct: customMkt,
                      rate_bps: customBps,
                      sector_overrides: {},
                    })
                    await onRefresh(rep)
                  })
                }
                className="rounded-lg border border-slate-300 bg-slate-50 px-3 py-1 text-xs font-semibold text-slate-800 hover:bg-slate-100"
              >
                Run Custom
              </button>
            </div>
          </div>

          <div className="space-y-2">
            {stress_results.map((sr) => {
              const isBreach = sr.breaches_limit || sr.portfolio_pnl_pct <= limits.max_drawdown_pct
              const isWarn = !isBreach && sr.portfolio_pnl_pct <= -4
              const pnlBadgeClass = isBreach
                ? 'bg-rose-100 text-rose-800 border border-rose-200'
                : isWarn
                  ? 'bg-amber-100 text-amber-800 border border-amber-200'
                  : sr.portfolio_pnl_pct >= 0
                    ? 'bg-emerald-100 text-emerald-800 border border-emerald-200'
                    : 'bg-slate-100 text-slate-700 border border-slate-200'

              return (
                <div
                  key={sr.scenario_id}
                  className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs ${
                    isBreach
                      ? 'border-rose-200 bg-rose-50/80 text-rose-900'
                      : isWarn
                        ? 'border-amber-200 bg-amber-50/40 text-slate-900'
                        : 'border-slate-200 bg-slate-50/70 text-slate-800'
                  }`}
                >
                  <div>
                    <span className="font-semibold">{sr.name}</span>
                    <span className="ml-2 text-[11px] text-slate-500">{sr.description}</span>
                  </div>
                  <div className="flex items-center gap-2 font-mono font-semibold">
                    <span className={`rounded-md px-2 py-0.5 ${pnlBadgeClass}`}>
                      {sr.portfolio_pnl_pct >= 0 ? '+' : ''}
                      {sr.portfolio_pnl_pct}%
                    </span>
                    <span className="text-slate-600">
                      (INR {sr.portfolio_pnl_inr.toLocaleString('en-IN')})
                    </span>
                    {sr.breaches_limit && <span className="font-bold text-rose-700">BREACH</span>}
                  </div>
                </div>
              )
            })}
          </div>

          {rebalance_proposal?.triggered_by_stress && (
            <div className="mt-3 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              <strong>Drawdown Guard Proposal:</strong> {rebalance_proposal.notes.join(' ')} Target cash:{' '}
              {rebalance_proposal.target_cash_pct}%.
            </div>
          )}

          {analysisRiskBlock?.scenario_stress_impacts?.length > 0 && (
            <div className="mt-3 rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-900">
              <strong>Scenario Shock Portfolio Impact (No Auto-Trade):</strong>{' '}
              {analysisRiskBlock.scenario_stress_impacts.map((si, idx) => (
                <span key={idx}>
                  {si.rate_bps >= 0 ? `+${si.rate_bps}` : si.rate_bps} bps → {si.portfolio_pnl_pct}% (INR{' '}
                  {si.portfolio_pnl_inr.toLocaleString('en-IN')})
                </span>
              ))}
            </div>
          )}
        </section>
      </div>

      <div className="text-xs text-slate-500">{disclosures.join(' • ')}</div>
    </div>
  )
}
