import { useState } from 'react'
import { AlertTriangle, BookOpen, CheckCircle2, ExternalLink, Scale, XCircle } from 'lucide-react'
import { isSafeHttpUrl } from '../utils/market'

const DIR_COLOR = {
  outperform: 'text-emerald-700 border-emerald-200 bg-emerald-50',
  underperform: 'text-rose-700 border-rose-200 bg-rose-50',
  neutral: 'text-slate-700 border-slate-200 bg-slate-100',
}

function formatSourceLabel(url) {
  if (!url) return 'Official record'
  if (url.startsWith('http://') || url.startsWith('https://')) {
    try {
      return new URL(url).hostname.replace(/^www\./, '')
    } catch {
      return 'Source link'
    }
  }
  if (url.startsWith('local://')) return 'Local market cache'
  if (url.startsWith('mcp:')) return 'NSE MCP feed'
  return url
}

function formatLimitationCard(text) {
  const low = text.toLowerCase()
  const cleanText = text
    .replace(/\btier1_official\b/gi, 'official')
    .replace(/\s*\(tier3_vendor\)/gi, '')
    .replace(/\btier3_vendor\b/gi, 'unofficial vendor')

  if (low.includes('unadjusted')) {
    return {
      category: 'Price Basis',
      badge: 'Unadjusted Prices',
      badgeCls: 'border-amber-200 bg-amber-50 text-amber-800',
      description: cleanText,
    }
  }
  if (low.includes('intraday')) {
    return {
      category: 'Data Cadence',
      badge: 'Daily / Delayed Only',
      badgeCls: 'border-slate-200 bg-slate-100 text-slate-700',
      description: cleanText,
    }
  }
  if (low.includes('no tier1') || low.includes('results excerpt')) {
    return {
      category: 'Company Filings',
      badge: 'Missing Official Results',
      badgeCls: 'border-rose-200 bg-rose-50 text-rose-700',
      description: cleanText,
    }
  }
  if (low.includes('vendor') || low.includes('tier3')) {
    return {
      category: 'Valuation Ratios',
      badge: 'Unofficial / Vendor Only',
      badgeCls: 'border-amber-200 bg-amber-50 text-amber-800',
      description: cleanText,
    }
  }
  if (low.includes('cache') || low.includes('stale')) {
    return {
      category: 'Freshness',
      badge: 'Cached Snapshot',
      badgeCls: 'border-sky-200 bg-sky-50 text-sky-700',
      description: cleanText,
    }
  }
  return {
    category: 'Coverage Note',
    badge: 'Disclosure',
    badgeCls: 'border-slate-200 bg-slate-100 text-slate-700',
    description: cleanText,
  }
}

export function DebateAndVerdictPanel({ report }) {
  const [expandedCiteIdx, setExpandedCiteIdx] = useState({})
  const [showAllClaims, setShowAllClaims] = useState(false)

  if (!report) return null
  const { verdict, forecast, debate, claims, evidence_gaps, degraded_mode } = report
  const comp = forecast.components

  return (
    <div className="space-y-6">
      {degraded_mode?.active && (
        <div role="status" className="rounded-2xl border border-amber-300 bg-amber-50 p-5 text-sm text-amber-900">
          <div className="flex items-center gap-2 font-semibold">
            <AlertTriangle className="h-4 w-4 text-amber-600" aria-hidden="true" />
            Rule-Based Fallback Active: {degraded_mode.message}
          </div>
          {degraded_mode.reasons?.length > 0 && (
            <p className="mt-1.5 text-sm text-amber-800">{degraded_mode.reasons.join(' | ')}</p>
          )}
        </div>
      )}

      {/* Calibrated Forecast & Research Verdict */}
      <div className="grid gap-5 lg:grid-cols-12">
        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs lg:col-span-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-600">
              Calibrated Forecast ({forecast.horizon_weeks}W)
            </h2>
            <span className={`rounded-full border px-3 py-1 text-xs font-semibold ${DIR_COLOR[forecast.direction]}`}>
              {forecast.direction.toUpperCase()} · {forecast.direction_label}
            </span>
          </div>

          <div className="mt-4 flex items-baseline gap-3">
            <span className="text-4xl font-extrabold tracking-tight text-slate-900">
              {(forecast.final_probability * 100).toFixed(2)}%
            </span>
            <span className="text-sm font-medium text-slate-500">vs {report.benchmark}</span>
          </div>
          <p className="mt-2 text-sm leading-relaxed text-slate-600">{forecast.question}</p>

          <div className="mt-5 grid grid-cols-2 gap-3.5 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm">
            <div>
              <span className="text-xs text-slate-500">Research Judge ({comp.weights.judge})</span>
              <div className="mt-0.5 font-mono font-semibold text-slate-900">
                {comp.judge_probability != null ? `${(comp.judge_probability * 100).toFixed(2)}%` : 'Unavailable'}
              </div>
            </div>
            <div>
              <span className="text-xs text-slate-500">Quant Baseline ({comp.weights.quant})</span>
              <div className="mt-0.5 font-mono font-semibold text-slate-900">
                {(comp.quant_probability * 100).toFixed(2)}%
              </div>
            </div>
            <div>
              <span className="text-xs text-slate-500">Evidence Shrink</span>
              <div className="mt-0.5 font-mono font-semibold text-slate-900">{comp.evidence_shrink_factor}x</div>
            </div>
            <div>
              <span className="text-xs text-slate-500">Issue Price / ^NSEI</span>
              <div className="mt-0.5 font-mono text-slate-900">
                {forecast.ticker_price_at_issue ?? '—'} / {forecast.benchmark_level_at_issue ?? '—'}
              </div>
            </div>
          </div>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs lg:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-lg font-bold text-slate-900">
              <Scale className="h-5 w-5 text-indigo-600" aria-hidden="true" />
              Research Verdict
            </h2>
          </div>

          <p className="mt-3 text-base leading-relaxed text-slate-700">{verdict.rationale}</p>

          {verdict.key_drivers.length > 0 && (
            <div className="mt-5 space-y-2.5">
              <div className="text-xs font-bold uppercase tracking-wider text-slate-500">
                Key Drivers
              </div>
              {verdict.key_drivers.map((kd, i) => (
                <div key={i} className="rounded-xl border border-slate-200 bg-slate-50/80 px-4 py-3 text-sm leading-relaxed text-slate-800">
                  {kd.driver}
                </div>
              ))}
            </div>
          )}

          {verdict.what_would_change_my_mind.length > 0 && (
            <div className="mt-5 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm leading-relaxed text-slate-700">
              <span className="font-semibold text-slate-900">What would change this view: </span>
              {verdict.what_would_change_my_mind.join(' • ')}
            </div>
          )}
        </section>
      </div>

      {/* Three-Way Debate */}
      <section aria-labelledby="debate-heading">
        <h2 id="debate-heading" className="mb-3 text-base font-bold text-slate-900">Three-Way Research Debate</h2>
        <div className="grid gap-5 md:grid-cols-3">
          {debate.map((agent) => (
            <div key={agent.agent} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
              <div className="mb-3 flex items-center justify-between">
                <div>
                  <h3 className="text-base font-bold text-slate-900">{agent.agent}</h3>
                  <span className="text-xs font-medium uppercase tracking-wider text-slate-600">
                    {agent.stance}
                  </span>
                </div>
                {agent.failed ? (
                  <XCircle className="h-5 w-5 text-rose-500" aria-hidden="true" />
                ) : (
                  <CheckCircle2 className="h-5 w-5 text-emerald-600" aria-hidden="true" />
                )}
              </div>

              {agent.failed && (
                <p className="mb-3 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">
                  {agent.failure_reason}
                </p>
              )}

              <div className="space-y-2.5">
                {agent.arguments.map((arg, idx) => (
                  <div key={idx} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 text-sm leading-relaxed text-slate-800">
                    {arg.text}
                  </div>
                ))}
              </div>

              {agent.dropped_arguments.length > 0 && (
                <div className="mt-3 border-t border-slate-200 pt-2.5 text-xs font-medium text-amber-700">
                  {agent.dropped_arguments.length} unsupported claim(s) filtered by Citation Guard
                </div>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* Verified Claims & Citations (Full Width) */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-slate-700">
            <BookOpen className="h-4 w-4 text-emerald-600" aria-hidden="true" />
            Verified Claims & Citations ({claims.length})
          </h2>
          {claims.length > 4 && (
            <button
              type="button"
              aria-expanded={showAllClaims}
              onClick={() => setShowAllClaims((s) => !s)}
              className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700 transition hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            >
              {showAllClaims ? 'Show fewer' : `Show all ${claims.length} claims`}
            </button>
          )}
        </div>

        <div className="space-y-3.5">
          {(showAllClaims ? claims : claims.slice(0, 4)).map((c, idx) => {
            const showRaw = !!expandedCiteIdx[idx]
            return (
              <div key={idx} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 text-sm">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <h3 className="font-semibold text-slate-900">{c.claim}</h3>
                  {isSafeHttpUrl(c.url) ? (
                    <a
                      href={c.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-semibold text-indigo-700 transition hover:bg-indigo-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
                    >
                      <span>{formatSourceLabel(c.url)}</span>
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                    </a>
                  ) : (
                    <span className="shrink-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600">
                      {formatSourceLabel(c.url)}
                    </span>
                  )}
                </div>

                <p className="mt-2.5 border-l-2 border-emerald-300 pl-3.5 text-sm italic leading-relaxed text-slate-600">
                  “{c.verbatim_excerpt}”
                </p>

                <div className="mt-2.5 flex items-center justify-between gap-2">
                  <button
                    type="button"
                    aria-expanded={showRaw}
                    onClick={() => setExpandedCiteIdx((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                    className="text-xs font-medium text-slate-500 hover:text-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
                  >
                    {showRaw ? 'Hide citation key' : 'Show citation key'}
                  </button>
                  {showRaw && (
                    <span className="rounded bg-slate-200/70 px-2 py-0.5 font-mono text-xs text-slate-700">
                      {c.fact_ids.join(', ')}
                    </span>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </section>

      {/* Data Limitations & Coverage Notes (Full Width, Below Verified Claims) */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold uppercase tracking-wider text-slate-700">
            Data Limitations & Coverage Notes
          </h2>
          <span className="text-xs font-medium text-slate-500">
            {evidence_gaps.length} disclosure(s) for {report.ticker}
          </span>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {evidence_gaps.map((g, idx) => {
            const card = formatLimitationCard(g)
            return (
              <div key={idx} className="flex flex-col justify-between rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-bold uppercase tracking-wide text-slate-600">
                      {card.category}
                    </span>
                    <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${card.badgeCls}`}>
                      {card.badge}
                    </span>
                  </div>
                  <p className="mt-2.5 text-sm leading-relaxed text-slate-700">{card.description}</p>
                </div>
              </div>
            )
          })}
        </div>

        <details className="mt-5 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-600">
          <summary className="cursor-pointer font-semibold text-slate-700">
            Diagnostics
          </summary>
          <div className="mt-2.5 space-y-1 font-mono text-xs text-slate-600">
            <div>FactSheet: {report.fact_sheet_summary?.total_facts} facts · hash={report.fact_sheet_summary?.sheet_hash}</div>
            <div>LLM calls: {report.llm_summary?.calls_this_run ?? 0} · cached={String(report.from_cache)}</div>
            <div>Total wall: {report.timings?.total_ms} ms</div>
          </div>
        </details>
      </section>
    </div>
  )
}
