// Real API client for FastAPI backend.
// Strict fail-closed design: errors propagate directly to the UI,
// with no synthetic prices, fake trades, or simulated demo fallbacks.

import type {
  AccountRow,
  BacktestResult,
  CandidateItem,
  CandidateUniverseResponse,
  CandleRow,
  CleanupResult,
  ConfigInfo,
  DatabaseMonitoringStats,
  EngineStatus,
  EventRow,
  IndicatorRow,
  PaperTradeRequest,
  PaperTradeResult,
  PopularStock,
  SignalRow,
  StockQuote,
  TradeRow,
  WatchlistEntry,
  IntradayStatusResponse,
  IntradayScannerItem,
  IntradayPositionItem,
  IntradayTradeItem,
  IntradayEventItem,
  IntradayCostsBreakdown,
} from './types'

let lastApiError: string | null = null
let apiConnected: boolean = true

export function getApiHealth(): { connected: boolean; error: string | null } {
  return { connected: apiConnected, error: lastApiError }
}

export function getMode(): string {
  return 'live'
}

async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  try {
    const response = await fetch(path, {
      ...options,
      headers: {
        Accept: 'application/json',
        ...(options?.headers ?? {}),
      },
    })
    if (!response.ok) {
      let detail = `HTTP ${response.status}`
      try {
        const body = await response.json()
        if (body && typeof body.detail === 'string') {
          detail = body.detail
        }
      } catch {
        // use default HTTP error
      }
      throw new Error(detail)
    }
    const data = (await response.json()) as T
    apiConnected = true
    lastApiError = null
    return data
  } catch (error) {
    apiConnected = false
    lastApiError = error instanceof Error ? error.message : String(error)
    console.error(`[desk API error] ${path}:`, error)
    throw error
  }
}

// ---------------------------------------------------------------------
// Static NSE Popular Stocks Catalog (Metadata Only - No Mock Pricing)
// ---------------------------------------------------------------------

export const POPULAR_NSE_SYMBOLS: PopularStock[] = [
  { symbol: 'TCS', full_symbol: 'TCS-EQ', name: 'Tata Consultancy Services', sector: 'IT / Tech', anchor: 0 },
  { symbol: 'RELIANCE', full_symbol: 'RELIANCE-EQ', name: 'Reliance Industries', sector: 'Energy / Retail', anchor: 0 },
  { symbol: 'INFY', full_symbol: 'INFY-EQ', name: 'Infosys', sector: 'IT / Tech', anchor: 0 },
  { symbol: 'SBIN', full_symbol: 'SBIN-EQ', name: 'State Bank of India', sector: 'Banking / PSU', anchor: 0 },
  { symbol: 'HDFCBANK', full_symbol: 'HDFCBANK-EQ', name: 'HDFC Bank', sector: 'Banking / Private', anchor: 0 },
  { symbol: 'TATAMOTORS', full_symbol: 'TATAMOTORS-EQ', name: 'Tata Motors', sector: 'Automobile', anchor: 0 },
  { symbol: 'ICICIBANK', full_symbol: 'ICICIBANK-EQ', name: 'ICICI Bank', sector: 'Banking / Private', anchor: 0 },
  { symbol: 'WIPRO', full_symbol: 'WIPRO-EQ', name: 'Wipro', sector: 'IT / Tech', anchor: 0 },
  { symbol: 'KROSS', full_symbol: 'KROSS-EQ', name: 'Kross', sector: 'Auto Ancillary', anchor: 0 },
  { symbol: 'LT', full_symbol: 'LT-EQ', name: 'Larsen & Toubro', sector: 'Infrastructure', anchor: 0 },
  { symbol: 'ITC', full_symbol: 'ITC-EQ', name: 'ITC', sector: 'FMCG', anchor: 0 },
  { symbol: 'BHARTIARTL', full_symbol: 'BHARTIARTL-EQ', name: 'Bharti Airtel', sector: 'Telecom', anchor: 0 },
]

// ---------------------------------------------------------------------
// Public Read Endpoints (Strict Backend Calls)
// ---------------------------------------------------------------------

export async function fetchStatus(): Promise<EngineStatus> {
  return await apiFetch<EngineStatus>('/api/status')
}

export async function fetchConfig(): Promise<ConfigInfo> {
  return await apiFetch<ConfigInfo>('/api/config')
}

export async function fetchWatchlist(): Promise<WatchlistEntry[]> {
  const data = await apiFetch<{ symbols: WatchlistEntry[] }>('/api/watchlist')
  return data.symbols
}

export async function fetchAccounts(): Promise<AccountRow[]> {
  const data = await apiFetch<{ accounts: AccountRow[] }>('/api/accounts')
  return data.accounts
}

export async function fetchTrades(symbol?: string): Promise<TradeRow[]> {
  const query = symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''
  const data = await apiFetch<{ trades: TradeRow[] }>(`/api/trades${query}`)
  return data.trades
}

export async function fetchCandles(symbol: string, interval = '5min'): Promise<CandleRow[]> {
  const data = await apiFetch<{ candles: CandleRow[] }>(
    `/api/candles/${encodeURIComponent(symbol)}?interval=${interval}&limit=400`,
  )
  return data.candles
}

export async function fetchSignals(symbol: string): Promise<SignalRow[]> {
  const data = await apiFetch<{ signals: SignalRow[] }>(
    `/api/signals/${encodeURIComponent(symbol)}?limit=120`,
  )
  return data.signals
}

export async function fetchIndicators(symbol: string): Promise<IndicatorRow[]> {
  const data = await apiFetch<{ rows: IndicatorRow[] }>(
    `/api/indicators/${encodeURIComponent(symbol)}?limit=160`,
  )
  return data.rows
}

export async function fetchEvents(): Promise<EventRow[]> {
  const data = await apiFetch<{ events: EventRow[] }>('/api/events?limit=120')
  return data.events
}

export async function fetchBacktest(symbol: string, days = 30): Promise<BacktestResult> {
  const params = new URLSearchParams({ days: String(days) })
  return await apiFetch<BacktestResult>(
    `/api/backtest/${encodeURIComponent(symbol)}?${params}`,
  )
}

export async function fetchPopularSymbols(): Promise<PopularStock[]> {
  const data = await apiFetch<{ symbols: PopularStock[] }>('/api/symbols/popular')
  return data.symbols
}

export async function fetchStockQuote(symbol: string): Promise<StockQuote> {
  const norm = symbol.trim().toUpperCase()
  return await apiFetch<StockQuote>(`/api/paper/quote/${encodeURIComponent(norm)}`)
}

// ---------------------------------------------------------------------
// Mutations (Real Backend Actions - Fail Closed on Error)
// ---------------------------------------------------------------------

export async function startEngine(simulate = false): Promise<{ status: string; mode?: string }> {
  const response = await fetch('/api/engine/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ simulate }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to start engine`)
  }
  return response.json()
}

export async function stopEngine(): Promise<{ status: string }> {
  const response = await fetch('/api/engine/stop', {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to stop engine`)
  }
  return response.json()
}

export async function addSymbol(payload: {
  symbol: string
  initial_capital: number
  max_position_value: number
  max_position_pct: number
}): Promise<{ symbol: string; token: string | null; token_status: string }> {
  const response = await fetch('/api/watchlist', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to add symbol`)
  }
  return response.json()
}

export async function removeSymbol(symbol: string): Promise<void> {
  const response = await fetch(`/api/watchlist/${encodeURIComponent(symbol)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to remove symbol`)
  }
}

export async function patchSymbol(
  symbol: string,
  patch: { enabled?: boolean; initial_capital?: number; max_position_value?: number; max_position_pct?: number },
): Promise<void> {
  const response = await fetch(`/api/watchlist/${encodeURIComponent(symbol)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(patch),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to update symbol`)
  }
}

export async function resolveTokens(): Promise<Record<string, string | null>> {
  const response = await fetch('/api/watchlist/resolve', {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to resolve tokens`)
  }
  const body = await response.json()
  return body.resolved ?? {}
}

export async function importHistory(symbol: string, days: number): Promise<{ candles: number }> {
  const response = await fetch('/api/history/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ symbol, days }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to import history`)
  }
  return response.json()
}

export async function executePaperTrade(payload: PaperTradeRequest): Promise<PaperTradeResult> {
  const response = await fetch('/api/paper/trade', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(payload),
  })

  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `HTTP ${response.status}: Failed to execute paper trade`)
  }

  return response.json()
}

// ---------------------------------------------------------------------
// Dynamic Candidate Universe Endpoints
// ---------------------------------------------------------------------

export async function fetchCandidates(): Promise<CandidateUniverseResponse> {
  return await apiFetch<CandidateUniverseResponse>('/api/candidates')
}

export async function addCandidate(query: string): Promise<{
  status: string
  message: string
  candidate: CandidateItem
}> {
  return await apiFetch<{
    status: string
    message: string
    candidate: CandidateItem
  }>('/api/candidates/add', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query }),
  })
}

// ---------------------------------------------------------------------
// Database Monitoring & Retention Endpoints
// ---------------------------------------------------------------------

export async function fetchDatabaseMonitoring(): Promise<DatabaseMonitoringStats> {
  return await apiFetch<DatabaseMonitoringStats>('/api/database/monitoring')
}

export async function triggerRetentionCleanup(retentionDays: number = 7): Promise<CleanupResult> {
  return await apiFetch<CleanupResult>('/api/database/cleanup', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ retention_days: retentionDays }),
  })
}

// ---------------------------------------------------------------------
// Dedicated Intraday Paper Trading Endpoints
// ---------------------------------------------------------------------

export async function fetchIntradayStatus(): Promise<IntradayStatusResponse> {
  return await apiFetch<IntradayStatusResponse>('/api/intraday/status')
}

export async function fetchIntradayScanner(): Promise<IntradayScannerItem[]> {
  return await apiFetch<IntradayScannerItem[]>('/api/intraday/scanner')
}

export async function fetchIntradayPositions(): Promise<IntradayPositionItem[]> {
  return await apiFetch<IntradayPositionItem[]>('/api/intraday/positions')
}

export async function fetchIntradayTrades(limit: number = 50): Promise<IntradayTradeItem[]> {
  return await apiFetch<IntradayTradeItem[]>(`/api/intraday/trades?limit=${limit}`)
}

export async function fetchIntradayEvents(limit: number = 50): Promise<IntradayEventItem[]> {
  return await apiFetch<IntradayEventItem[]>(`/api/intraday/events?limit=${limit}`)
}

export async function startIntradayEngine(): Promise<{ status: string; started_at?: string; message?: string }> {
  return await apiFetch('/api/intraday/start', { method: 'POST' })
}

export async function stopIntradayEngine(): Promise<{ status: string; stopped_at?: string; message?: string }> {
  return await apiFetch('/api/intraday/stop', { method: 'POST' })
}

export async function squareOffIntraday(symbol?: string): Promise<{ status: string; closed_positions?: any[]; message?: string }> {
  return await apiFetch('/api/intraday/squareoff', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ symbol: symbol || null }),
  })
}

export async function calculateIntradayCostsApi(
  buyPrice: number,
  sellPrice: number,
  quantity: number,
  slippagePct: number = 0.0002
): Promise<IntradayCostsBreakdown> {
  const params = new URLSearchParams({
    buy_price: buyPrice.toString(),
    sell_price: sellPrice.toString(),
    quantity: quantity.toString(),
    slippage_pct: slippagePct.toString(),
  })
  return await apiFetch<IntradayCostsBreakdown>(`/api/intraday/costs/calculator?${params.toString()}`)
}



// ---------------------------------------------------------------------
// Isolated Research Signal Observer Endpoints (Read-Only)
// ---------------------------------------------------------------------

export async function fetchObserverStatus(): Promise<import('./types').ResearchObserverStatus> {
  return await apiFetch('/api/research/observer/status')
}

export async function fetchObserverSignals(limit: number = 200): Promise<{
  research_only: boolean
  count: number
  signals: import('./types').ResearchObserverSignalItem[]
}> {
  return await apiFetch(`/api/research/observer/signals?limit=${limit}`)
}

export async function fetchObserverMetrics(dateIst?: string): Promise<import('./types').ResearchObserverMetrics> {
  const q = dateIst ? `?date_ist=${encodeURIComponent(dateIst)}` : ''
  return await apiFetch(`/api/research/observer/metrics${q}`)
}

export async function fetchObserverEvents(limit: number = 50): Promise<{
  research_only: boolean
  count: number
  events: import('./types').ResearchObserverEventItem[]
}> {
  return await apiFetch(`/api/research/observer/events?limit=${limit}`)
}
