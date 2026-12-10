import { memo, useMemo, useState } from 'react'
import { Pause, Play, RefreshCw, TrendingDown, TrendingUp } from 'lucide-react'
import { DEFAULT_UNIVERSE } from '../utils/market'

const MiniSparkline = memo(function MiniSparkline({ points, positive }) {
  const width = 64
  const height = 24
  const stroke = positive === null ? '#94a3b8' : positive ? '#10b981' : '#f43f5e'

  const coords = useMemo(() => {
    if (!Array.isArray(points) || points.length < 2) return null
    const min = Math.min(...points)
    const max = Math.max(...points)
    const span = max - min || 1
    const pad = 2
    return points
      .map((val, idx) => {
        const x = pad + (idx / (points.length - 1)) * (width - pad * 2)
        const y = height - pad - ((val - min) / span) * (height - pad * 2)
        return `${x.toFixed(1)},${y.toFixed(1)}`
      })
      .join(' ')
  }, [points])

  if (!coords) {
    return (
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="shrink-0" aria-hidden="true" focusable="false">
        <line x1="2" y1={height / 2} x2={width - 2} y2={height / 2} stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="3 3" />
      </svg>
    )
  }

  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="shrink-0" aria-hidden="true" focusable="false">
      <polyline fill="none" stroke={stroke} strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" points={coords} />
    </svg>
  )
})

export function LiveTrendsStrip({ snapshots, selectedTicker, onSelectTicker, onRefresh, refreshing, lang }) {
  const [paused, setPaused] = useState(false)

  const cards = useMemo(
    () => (snapshots && snapshots.length > 0 ? snapshots : DEFAULT_UNIVERSE),
    [snapshots]
  )

  const renderCards = (prefix) =>
    cards.map((c) => {
      const isSelected = c.ticker === selectedTicker
      const has4w = typeof c.ret4w === 'number'
      const pos4w = has4w ? c.ret4w >= 0 : null
      const pos1w = typeof c.ret1w === 'number' && c.ret1w >= 0

      return (
        <button
          key={`${prefix}-${c.ticker}`}
          type="button"
          aria-pressed={isSelected}
          aria-label={`Select ${c.ticker}, ${c.sector}`}
          onClick={() => onSelectTicker(c.ticker)}
          className={`mx-2 flex w-[250px] shrink-0 flex-col justify-between rounded-xl border p-3.5 text-left transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
            isSelected
              ? 'border-indigo-500 bg-indigo-50/40 shadow-sm'
              : 'border-slate-200 bg-white hover:border-slate-300 hover:shadow-sm'
          }`}
        >
          <div className="flex min-h-[42px] items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="truncate text-sm font-bold leading-tight text-slate-900">{c.ticker}</div>
              <div className="mt-0.5 truncate text-xs leading-tight text-slate-600">{c.sector}</div>
            </div>
            {has4w && (
              <span
                className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                  pos4w ? 'bg-emerald-50 text-emerald-800' : 'bg-rose-50 text-rose-800'
                }`}
              >
                {pos4w ? <TrendingUp className="h-3 w-3" aria-hidden="true" /> : <TrendingDown className="h-3 w-3" aria-hidden="true" />}
                {pos4w ? `+${c.ret4w.toFixed(1)}%` : `${c.ret4w.toFixed(1)}%`} 4W
              </span>
            )}
          </div>

          <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-slate-100 pt-2.5">
            <div>
              <div className="font-mono text-base font-bold leading-none text-slate-900">
                {c.price != null ? `₹${c.price.toLocaleString('en-IN')}` : '—'}
              </div>
              {typeof c.ret1w === 'number' ? (
                <div className={`mt-1 font-mono text-xs font-medium ${pos1w ? 'text-emerald-700' : 'text-rose-700'}`}>
                  1W {pos1w ? `+${c.ret1w.toFixed(2)}%` : `${c.ret1w.toFixed(2)}%`}
                </div>
              ) : (
                <div className="mt-1 text-xs text-slate-600">Daily close</div>
              )}
            </div>
            <MiniSparkline points={c.sparkline} positive={pos4w} />
          </div>
        </button>
      )
    })

  return (
    <section className="mx-auto max-w-7xl px-4 pt-4">
      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">
            {lang === 'hi' ? 'लाइव स्टॉक और सेक्टर रुझान' : 'Live Stock & Sector Trends'}
          </h2>
          <p className="text-xs text-slate-500">
            {lang === 'hi'
              ? 'कार्ड पर क्लिक करके स्टॉक चुनें • होवर करने पर स्क्रॉल रुकता है'
              : 'Click any stock card to select it • Hover to pause scrolling'}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            aria-pressed={paused}
            onClick={() => setPaused((p) => !p)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-xs transition hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            {paused ? <Play className="h-3.5 w-3.5 text-indigo-600" aria-hidden="true" /> : <Pause className="h-3.5 w-3.5 text-slate-600" aria-hidden="true" />}
            {paused ? (lang === 'hi' ? 'चलाएं' : 'Resume') : lang === 'hi' ? 'रोकें' : 'Pause'}
          </button>
          <button
            type="button"
            disabled={refreshing}
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-xs transition hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 text-slate-600 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
            {lang === 'hi' ? 'रीफ्रेश' : 'Refresh'}
          </button>
        </div>
      </div>

      <div className="marquee-container overflow-hidden rounded-2xl border border-slate-200/80 bg-slate-100/70 py-2.5" aria-label="Stock trend cards">
        <div className={`animate-marquee-slow ${paused ? 'marquee-paused' : ''}`}>
          {renderCards('t1')}
          <div aria-hidden="true" className="flex">
            {renderCards('t2')}
          </div>
        </div>
      </div>
    </section>
  )
}
