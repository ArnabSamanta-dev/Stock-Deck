import { useEffect, useRef, useState } from 'react'
import { Loader2, Play, Search } from 'lucide-react'
import { api, streamAnalysis } from './api'
import { DEFAULT_UNIVERSE } from './utils/market'
import { TopTickerStrip } from './components/TopTickerStrip'
import { GuardrailsBanner } from './components/GuardrailsBanner'
import { LiveTrendsStrip } from './components/LiveTrendsStrip'
import { PlainLanguageExplainer } from './components/PlainLanguageExplainer'
import { ShockInjectorPanel } from './components/ShockInjectorPanel'
import { DebateAndVerdictPanel } from './components/DebateAndVerdictPanel'
import { PortfolioRiskPanel } from './components/PortfolioRiskPanel'

const STAGE_LABELS = {
  en: {
    market_data: 'Fetching market data...',
    screen_verify: 'Screening & verifying news...',
    fact_sheet: 'Building verified fact sheet...',
    debate: 'Debating bull, bear & skeptic views...',
    judge: 'Synthesizing judge verdict...',
    forecast: 'Calibrating forecast & risk...',
    default: 'Analyzing market data & news...',
  },
  hi: {
    market_data: 'बाज़ार डेटा प्राप्त हो रहा है...',
    screen_verify: 'समाचारों की जांच और सत्यापन जारी है...',
    fact_sheet: 'प्रमाणित तथ्य-पत्र बन रहा है...',
    debate: 'तेजी, मंदी और संदेह पक्ष की बहस जारी है...',
    judge: 'मुख्य निर्णय तैयार हो रहा है...',
    forecast: 'अनुमान और जोखिम की गणना हो रही है...',
    default: 'बाज़ार डेटा और समाचारों का विश्लेषण जारी है...',
  },
}

export default function App() {
  const [universe, setUniverse] = useState(DEFAULT_UNIVERSE)
  const [marketSnapshots, setMarketSnapshots] = useState([])
  const [refreshingMarkets, setRefreshingMarkets] = useState(false)
  const [tickerVisible, setTickerVisible] = useState(true)

  const [ticker, setTicker] = useState('HDFCBANK.NS')
  const [horizonWeeks, setHorizonWeeks] = useState(4)
  const [useCache, setUseCache] = useState(true)
  const [injectedItems, setInjectedItems] = useState([])
  const [report, setReport] = useState(null)
  const [riskReport, setRiskReport] = useState(null)
  const [progressEvents, setProgressEvents] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [lookupRunId, setLookupRunId] = useState('')
  const [showLoadReport, setShowLoadReport] = useState(false)
  const [activeTab, setActiveTab] = useState('research')
  const [lang, setLang] = useState('en')
  const latestRunSeqRef = useRef(0)

  const refreshMarkets = async (stocksList = universe) => {
    setRefreshingMarkets(true)
    try {
      const settled = await Promise.allSettled(stocksList.map((s) => api.getMarket(s.ticker)))
      const snaps = stocksList.map((s, idx) => {
        const res = settled[idx]
        if (res.status === 'fulfilled' && res.value) {
          const md = res.value
          const bars = md.snapshot?.bars || []
          const lastClose = bars.length > 0 ? bars[bars.length - 1].close : md.snapshot?.quote?.price ?? null
          return {
            ticker: s.ticker,
            name: s.name,
            sector: s.sector,
            price: lastClose,
            ret1w: md.features?.return_1w_pct ?? null,
            ret4w: md.features?.return_4w_pct ?? null,
            sparkline: bars.slice(-20).map((b) => b.close),
          }
        }
        return { ticker: s.ticker, name: s.name, sector: s.sector, price: null, ret1w: null, ret4w: null, sparkline: [] }
      })
      setMarketSnapshots(snaps)
    } finally {
      setRefreshingMarkets(false)
    }
  }

  const refreshPortfolio = async (overrideReport = null) => {
    if (overrideReport) {
      setRiskReport(overrideReport)
      return
    }
    const p = await api.getPortfolio()
    setRiskReport(p)
  }

  const runAnalysis = async (itemsOverride = null, tickerOverride = null) => {
    const seq = ++latestRunSeqRef.current
    const targetTicker = tickerOverride || ticker
    setLoading(true)
    setError('')
    setProgressEvents([])
    try {
      const items = itemsOverride !== null ? itemsOverride : injectedItems
      const rep = await streamAnalysis(
        {
          ticker: targetTicker,
          horizon_weeks: horizonWeeks,
          injected_items: items,
          use_cache: useCache,
        },
        {
          onProgress: (ev) => {
            if (seq === latestRunSeqRef.current) {
              setProgressEvents((prev) => [...prev, ev])
            }
          },
        }
      )
      if (seq !== latestRunSeqRef.current) return
      setReport(rep)
      await refreshPortfolio()
    } catch (e) {
      if (seq === latestRunSeqRef.current) {
        setError(e.message || 'Analysis failed')
      }
    } finally {
      if (seq === latestRunSeqRef.current) {
        setLoading(false)
      }
    }
  }

  const loadByRunId = async (e) => {
    e.preventDefault()
    if (!lookupRunId.trim()) return
    const seq = ++latestRunSeqRef.current
    setLoading(true)
    setError('')
    try {
      const rep = await api.getReport(lookupRunId.trim())
      if (seq !== latestRunSeqRef.current) return
      setReport(rep)
      setTicker(rep.ticker)
    } catch (e2) {
      if (seq === latestRunSeqRef.current) {
        setError(e2.message)
      }
    } finally {
      if (seq === latestRunSeqRef.current) {
        setLoading(false)
      }
    }
  }

  useEffect(() => {
    api
      .getUniverse()
      .then((d) => {
        if (d?.stocks?.length) {
          setUniverse(d.stocks)
          refreshMarkets(d.stocks).catch(() => {})
        } else {
          refreshMarkets(DEFAULT_UNIVERSE).catch(() => {})
        }
      })
      .catch(() => {
        refreshMarkets(DEFAULT_UNIVERSE).catch(() => {})
      })
    refreshPortfolio().catch(() => {})
    runAnalysis([]).catch(() => {})
  }, [])

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* 1. Top Scrolling Ticker Strip + Dismiss/Reopen */}
      <TopTickerStrip
        snapshots={marketSnapshots}
        visible={tickerVisible}
        onClose={() => setTickerVisible(false)}
        onReopen={() => setTickerVisible(true)}
      />

      {/* 2. Red/Rose Educational & Paper-Trading Disclaimer */}
      <GuardrailsBanner guardrails={report?.guardrails} />

      {/* 3. Compact stockdeck Brand Header */}
      <header className="border-b border-slate-200 bg-white px-4 py-3.5">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-baseline gap-2.5">
              <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
                stockdeck
              </h1>
              <span className="rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-700">
                NSE Research Desk
              </span>
            </div>
            <p className="mt-0.5 text-xs text-slate-600 sm:text-sm">
              {lang === 'hi'
                ? 'भारतीय खुदरा निवेशकों के लिए प्रमाणित शोध, बहस, जोखिम जांच और पेपर पोर्टफोलियो'
                : 'Evidence-backed research, multi-view debate, scenario testing, and paper portfolio risk management'}
            </p>
          </div>

          {(loading || report) && (
            <div
              aria-live="polite"
              className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3.5 py-1.5 text-xs font-medium text-slate-700"
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  loading ? 'animate-pulse bg-amber-500' : 'bg-emerald-500'
                }`}
              />
              <span>
                {loading
                  ? STAGE_LABELS[lang][progressEvents[progressEvents.length - 1]?.stage] ||
                    STAGE_LABELS[lang].default
                  : report?.from_cache ||
                      progressEvents.some((ev) => ev.stage === 'done' && ev.status === 'cache_hit')
                    ? lang === 'hi'
                      ? 'कैश्ड रिपोर्ट लोड की गई'
                      : 'Loaded cached report'
                    : lang === 'hi'
                      ? 'विश्लेषण तैयार है'
                      : 'Analysis ready'}
              </span>
            </div>
          )}
        </div>
      </header>

      {/* 4. Moving Live Stock & Sector Trends Strip */}
      <LiveTrendsStrip
        snapshots={marketSnapshots}
        selectedTicker={ticker}
        onSelectTicker={(t) => {
          setTicker(t)
          runAnalysis(null, t)
        }}
        onRefresh={() => refreshMarkets(universe)}
        refreshing={refreshingMarkets}
        lang={lang}
      />

      {/* 5. Floating Controls Bar */}
      <section className="mx-auto max-w-7xl px-4 pt-4" aria-label="Analysis controls">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-12 md:items-end">
            <div className="flex flex-col gap-1 md:col-span-4">
              <div className="flex items-center justify-between">
                <label htmlFor="stock-select" className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  Stock & Benchmark
                </label>
                <span className="text-xs font-medium text-slate-500">vs ^NSEI</span>
              </div>
              <select
                id="stock-select"
                value={ticker}
                onChange={(e) => {
                  const next = e.target.value
                  setTicker(next)
                  runAnalysis(null, next)
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-semibold text-slate-900 shadow-xs focus:border-indigo-500 focus:outline-none focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-indigo-600"
              >
                {universe.map((s) => (
                  <option key={s.ticker} value={s.ticker}>
                    {s.ticker} ({s.sector})
                  </option>
                ))}
              </select>
            </div>

            <div className="flex flex-col gap-1 md:col-span-2">
              <label htmlFor="horizon-select" className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                Horizon
              </label>
              <select
                id="horizon-select"
                value={horizonWeeks}
                onChange={(e) => setHorizonWeeks(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 shadow-xs focus:border-indigo-500 focus:outline-none focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-indigo-600"
              >
                {[1, 2, 4, 8, 12].map((w) => (
                  <option key={w} value={w}>
                    {w}W Horizon
                  </option>
                ))}
              </select>
            </div>

            <div className="flex flex-col gap-1 md:col-span-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                Cache Mode
              </span>
              <label
                htmlFor="cache-toggle"
                className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-sm font-medium text-slate-700"
              >
                <input
                  id="cache-toggle"
                  type="checkbox"
                  checked={useCache}
                  onChange={(e) => setUseCache(e.target.checked)}
                  className="h-4 w-4 accent-indigo-600"
                />
                Use Cache
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2 md:col-span-4">
              {showLoadReport ? (
                <form onSubmit={loadByRunId} className="flex items-center gap-1.5">
                  <label htmlFor="report-id-input" className="sr-only">
                    Report ID
                  </label>
                  <input
                    id="report-id-input"
                    type="text"
                    placeholder="Report ID"
                    value={lookupRunId}
                    onChange={(e) => setLookupRunId(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') setShowLoadReport(false)
                    }}
                    className="w-28 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-800 placeholder-slate-400 focus:border-indigo-500 focus:outline-none"
                  />
                  <button
                    type="submit"
                    aria-label="Fetch saved report"
                    className="rounded-lg border border-slate-300 bg-slate-50 p-2 text-slate-600 transition hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
                    title="Load stored report by run_id"
                  >
                    <Search className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setShowLoadReport(false)}
                    className="rounded-lg px-2 py-2 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
                  >
                    Cancel
                  </button>
                </form>
              ) : (
                <button
                  type="button"
                  aria-expanded={showLoadReport}
                  onClick={() => setShowLoadReport(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium text-slate-600 transition hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
                >
                  <Search className="h-3.5 w-3.5" aria-hidden="true" />
                  Load Saved Report
                </button>
              )}

              <button
                type="button"
                disabled={loading}
                onClick={() => runAnalysis()}
                className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-5 py-2 text-sm font-semibold text-white shadow-md shadow-indigo-500/25 transition hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:opacity-60"
              >
                {loading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}
                {lang === 'hi' ? 'विश्लेषण चलाएं' : 'Run Analysis'}
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 6. View Switcher */}
      <nav className="mx-auto max-w-7xl px-4 pt-5" aria-label="Workspace views">
        <div
          role="tablist"
          aria-label="Workspace sections"
          className="inline-flex rounded-xl border border-slate-200 bg-white p-1.5 shadow-xs"
        >
          <button
            id="tab-research"
            type="button"
            role="tab"
            aria-selected={activeTab === 'research'}
            aria-controls="panel-research"
            onClick={() => setActiveTab('research')}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
              activeTab === 'research'
                ? 'bg-indigo-600 text-white shadow-xs'
                : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
            }`}
          >
            {lang === 'hi' ? 'शोध, बहस और बाज़ार शॉक' : 'Research, Debate & Market Shocks'}
          </button>
          <button
            id="tab-portfolio"
            type="button"
            role="tab"
            aria-selected={activeTab === 'portfolio'}
            aria-controls="panel-portfolio"
            onClick={() => setActiveTab('portfolio')}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
              activeTab === 'portfolio'
                ? 'bg-indigo-600 text-white shadow-xs'
                : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
            }`}
          >
            {lang === 'hi' ? 'जोखिम इंजन और पेपर पोर्टफोलियो' : 'Risk Engine & Paper Portfolio'}
          </button>
        </div>
      </nav>

      {/* Main Content */}
      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6">
        {error && (
          <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs font-medium text-rose-800">
            {error}
          </div>
        )}

        {activeTab === 'research' ? (
          <div id="panel-research" role="tabpanel" aria-labelledby="tab-research" className="space-y-6">
            <PlainLanguageExplainer
              report={report}
              lang={lang}
              setLang={setLang}
              loading={loading}
              activeTicker={ticker}
            />
            <ShockInjectorPanel
              injectedItems={injectedItems}
              setInjectedItems={setInjectedItems}
              onRunWithItems={(items) => runAnalysis(items)}
              onClearReset={() => runAnalysis([])}
              loading={loading}
              report={report}
            />
            <DebateAndVerdictPanel report={report} />
          </div>
        ) : (
          <div id="panel-portfolio" role="tabpanel" aria-labelledby="tab-portfolio">
            <PortfolioRiskPanel
              riskReport={riskReport}
              onRefresh={refreshPortfolio}
              analysisRiskBlock={report?.risk_and_portfolio}
            />
          </div>
        )}
      </main>

      <footer className="border-t border-slate-200 bg-white px-4 py-4 text-center text-xs text-slate-600">
        stockdeck · Paper trading & educational research only · Not SEBI-registered investment advice
      </footer>
    </div>
  )
}
