import { useState } from 'react'
import { ShieldAlert, X } from 'lucide-react'

export function GuardrailsBanner({ guardrails }) {
  const [dismissed, setDismissed] = useState(false)
  if (dismissed) return null

  const shortText =
    guardrails?.short_disclaimer ||
    'Paper trading & educational research only — not SEBI-registered investment advice, no guaranteed returns.'

  return (
    <div
      role="region"
      aria-label="Regulatory and paper-trading disclaimer"
      className="max-h-9 overflow-hidden border-b border-rose-200 bg-rose-50 px-4 text-rose-900"
    >
      <div className="mx-auto flex h-9 max-w-7xl items-center justify-between gap-3 text-xs">
        <div className="flex min-w-0 items-center gap-2 truncate font-medium">
          <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-rose-600" aria-hidden="true" />
          <span className="truncate">{shortText}</span>
          <span className="hidden shrink-0 rounded-full border border-rose-300 bg-white px-2 py-0.5 text-[10px] font-bold tracking-wide text-rose-700 sm:inline-block">
            PAPER TRADING ONLY
          </span>
        </div>
        <button
          type="button"
          onClick={() => setDismissed(true)}
          className="shrink-0 rounded p-0.5 text-rose-600 transition hover:bg-rose-100 hover:text-rose-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-600"
          title="Dismiss regulatory notice"
          aria-label="Dismiss regulatory notice"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}
