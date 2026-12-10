import { useMemo } from 'react'
import { Radio, X } from 'lucide-react'
import { DEFAULT_UNIVERSE } from '../utils/market'

export function TopTickerStrip({ snapshots, visible, onClose, onReopen }) {
  const items = useMemo(
    () => (snapshots && snapshots.length > 0 ? snapshots : DEFAULT_UNIVERSE),
    [snapshots]
  )

  if (!visible) {
    return (
      <div className="border-b border-slate-200 bg-slate-100/90 px-4 py-1" aria-label="Market ticker collapsed">
        <div className="mx-auto flex max-w-7xl items-center justify-end">
          <button
            type="button"
            onClick={onReopen}
            className="inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-[11px] font-medium text-slate-600 transition hover:bg-slate-200 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            title="Reopen market ticker strip"
            aria-label="Reopen market ticker strip"
          >
            <Radio className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
            <span>Live Ticker</span>
          </button>
        </div>
      </div>
    )
  }

  const renderInlineItems = (prefix) =>
    items.map((item) => {
      const hasRet = typeof item.ret1w === 'number'
      const pos = hasRet && item.ret1w >= 0
      return (
        <span key={`${prefix}-${item.ticker}`} className="inline-flex items-center gap-2 px-5 text-xs">
          <span className="font-semibold tracking-wide text-slate-900">{item.ticker}</span>
          <span className="text-slate-500">{item.sector}</span>
          {item.price != null ? (
            <span className="font-mono font-medium text-slate-800">₹{item.price.toLocaleString('en-IN')}</span>
          ) : (
            <span className="font-mono text-slate-400">—</span>
          )}
          {hasRet && (
            <span className={`font-mono font-semibold ${pos ? 'text-emerald-700' : 'text-rose-700'}`}>
              {pos ? `+${item.ret1w.toFixed(2)}%` : `${item.ret1w.toFixed(2)}%`} (1W)
            </span>
          )}
          <span className="text-slate-300">•</span>
        </span>
      )
    })

  return (
    <div className="border-b border-slate-200 bg-slate-100 text-slate-800" role="region" aria-label="Live NSE market ticker">
      <div className="mx-auto flex max-w-7xl items-center gap-3 px-4 py-1.5">
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-emerald-700">
          <span className="h-2 w-2 rounded-full bg-emerald-500" aria-hidden="true" />
          NSE Watch
        </span>
        <div className="marquee-container relative min-w-0 flex-1 overflow-hidden" aria-live="off">
          <div className="animate-marquee whitespace-nowrap">
            {renderInlineItems('a')}
            <div aria-hidden="true" className="inline-flex">
              {renderInlineItems('b')}
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="shrink-0 rounded-md p-1 text-slate-500 transition hover:bg-slate-200 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          title="Hide market ticker strip"
          aria-label="Hide market ticker strip"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}
