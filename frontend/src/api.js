const API_BASE = ''

async function requestJson(url, options = {}) {
  const res = await fetch(`${API_BASE}${url}`, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const err = await res.json()
      detail = err.detail || detail
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail)
  }
  return res.json()
}

export const api = {
  getUniverse: () => requestJson('/api/universe'),
  getMarket: (ticker) => requestJson(`/api/market/${encodeURIComponent(ticker)}`),
  getReport: (runId) => requestJson(`/api/report/${encodeURIComponent(runId)}`),
  getLlmStats: () => requestJson('/api/llm/stats'),
  analyzePost: (payload) =>
    requestJson('/api/analyze', { method: 'POST', body: JSON.stringify(payload) }),
  getPortfolio: () => requestJson('/api/portfolio'),
  rebalancePortfolio: (payload) =>
    requestJson('/api/portfolio/rebalance', { method: 'POST', body: JSON.stringify(payload) }),
  checkOrder: (payload) =>
    requestJson('/api/portfolio/check-order', { method: 'POST', body: JSON.stringify(payload) }),
  executeOrder: (payload) =>
    requestJson('/api/portfolio/order', { method: 'POST', body: JSON.stringify(payload) }),
  stressPortfolio: (payload) =>
    requestJson('/api/portfolio/stress', { method: 'POST', body: JSON.stringify(payload) }),
  resetPortfolio: () => requestJson('/api/portfolio/reset', { method: 'POST' }),
}

/**
 * Stream analysis progress over SSE (GET when no injected_items, POST when injected_items exist),
 * falling back cleanly to POST /api/analyze if SSE fails.
 */
export async function streamAnalysis(payload, { onProgress }) {
  const hasInjected = Array.isArray(payload.injected_items) && payload.injected_items.length > 0

  try {
    const res = hasInjected
      ? await fetch('/api/analyze/stream', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        })
      : await fetch(
          `/api/analyze/stream?ticker=${encodeURIComponent(payload.ticker)}&horizon_weeks=${payload.horizon_weeks}&use_cache=${payload.use_cache}`
        )

    if (!res.ok || !res.body) {
      return await api.analyzePost(payload)
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let finalReport = null

    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const chunks = buffer.split('\n\n')
      buffer = chunks.pop() || ''

      for (const chunk of chunks) {
        const lines = chunk.split('\n')
        let eventName = 'message'
        let dataStr = ''
        for (const line of lines) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          else if (line.startsWith('data:')) dataStr += line.slice(5).trim()
        }
        if (!dataStr) continue
        const parsed = JSON.parse(dataStr)
        if (eventName === 'progress' && onProgress) onProgress(parsed)
        else if (eventName === 'report') finalReport = parsed
        else if (eventName === 'error') throw new Error(parsed.detail || 'Stream error')
      }
    }

    if (finalReport) return finalReport
  } catch {
    // Fallback to standard POST /api/analyze
  }
  return api.analyzePost(payload)
}
