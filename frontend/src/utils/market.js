export const DEFAULT_UNIVERSE = [
  { ticker: 'RELIANCE.NS', name: 'Reliance Industries', sector: 'Energy', price: null, ret1w: null, ret4w: null, sparkline: [] },
  { ticker: 'HDFCBANK.NS', name: 'HDFC Bank', sector: 'Banking', price: null, ret1w: null, ret4w: null, sparkline: [] },
  { ticker: 'TCS.NS', name: 'Tata Consultancy Services', sector: 'IT', price: null, ret1w: null, ret4w: null, sparkline: [] },
  { ticker: 'SUNPHARMA.NS', name: 'Sun Pharmaceutical', sector: 'Pharma', price: null, ret1w: null, ret4w: null, sparkline: [] },
]

export function isSafeHttpUrl(url) {
  if (typeof url !== 'string' || !url.trim()) return false
  try {
    const parsed = new URL(url.trim())
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}
