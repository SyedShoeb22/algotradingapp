export interface SymbolStatus {
  symbol: string
  exchange: string
  interval: string
  token: string | null
  token_status: string
  enabled: boolean
  last_price: number | null
  last_tick_at: string | null
  last_candle_start: string | null
  last_candle_age_min: number | null
  candle_count: number
  account: {
    initial_capital: number
    cash: number | null
    realized_pnl: number
  }
  position: {
    quantity: number
    average_price: number | null
    last_price: number | null
    unrealized_pnl: number
  } | null
  last_signal: string | null
  last_evaluation: string | null
  last_evaluation_reason: string | null
}

export interface CollectorStatus {
  type: string
  connected: boolean
  symbols: string[]
  ticks_received: number
  ticks_written: number
  status?: 'LIVE_CONNECTED' | 'STALE' | 'DISCONNECTED' | string
  market_session?: string
}

export interface EngineStatus {
  mode: string
  running: boolean
  uptime_seconds: number
  collector: CollectorStatus
  symbols: SymbolStatus[]
}

export interface WatchlistEntry {
  symbol: string
  exchange: string
  interval: string
  token: string | null
  token_status: string
  enabled: boolean
}

export interface AccountRow {
  symbol: string
  initial_capital: number
  cash: number
  realized_pnl: number
  position_value: number
  position: {
    quantity: number
    average_price: number | null
    last_price: number | null
    unrealized_pnl: number
  } | null
}

export interface TradeRow {
  id: number
  symbol: string
  side: string
  quantity: number
  price: number
  trade_value: number
  pnl: number | null
  strategy: string | null
  executed_at: string
}

export interface CandleRow {
  time: string
  open: number
  high: number
  low: number
  close: number
  volume: number
}

export interface SignalRow {
  candle_start: string
  signal: string
  processed_at: string
}

export interface IndicatorRow {
  time: string
  close: number
  ema_20: number | null
  ema_50: number | null
  rsi_14: number | null
  macd: number | null
  macd_signal: number | null
  signal: string
  reason: string
}

export interface EventRow {
  id: number
  level: string
  source: string
  message: string
  created_at: string
}

export interface BacktestResult {
  symbol: string
  interval: string
  initial_capital: number
  final_equity: number
  total_return_pct: number
  buy_signals: number
  sell_signals: number
  trades: {
    side: string
    quantity: number
    price: number
    time: string
    pnl?: number
  }[]
  equity_curve: { time: string; equity: number; close: number }[]
}

export interface ConfigInfo {
  mode: string
  running: boolean
  simulate: boolean
  angel_credentials_configured: boolean
  risk: {
    max_candle_age_minutes: number
    global_max_open_positions: number
  }
}

export interface PaperTradeRequest {
  symbol: string
  side: 'BUY' | 'SELL'
  quantity: number
  price?: number
  enable_auto_trading?: boolean
  initial_capital?: number
}

export interface PaperTradeResult {
  success: boolean
  trade: TradeRow
  account: {
    symbol: string
    initial_capital: number
    cash: number
    realized_pnl: number
  }
  position: {
    quantity: number
    average_price: number | null
    last_price: number | null
    unrealized_pnl: number
  }
}

export interface StockQuote {
  symbol: string
  input_symbol: string
  price: number
  exists_in_watchlist: boolean
  auto_trading_enabled: boolean
  account: {
    initial_capital: number
    cash: number
    realized_pnl: number
  }
  position: {
    quantity: number
    average_price: number | null
    last_price: number | null
    unrealized_pnl: number
  } | null
}

export interface PopularStock {
  symbol: string
  full_symbol: string
  name: string
  sector: string
  anchor: number
}

export interface CandidateItem {
  symbol: string
  name: string
  token: string
  exchange: string
  series: string
  live_subscription: 'Connected' | 'Disconnected' | 'LIVE_CONNECTED' | 'STALE' | 'DISCONNECTED' | string
  ltp: number | null
  last_tick_at: string | null
  candle_status: {
    start: string | null
    age_minutes: number | null
    tick_count: number
    source: string | null
  }
  strategy_signal: 'BUY' | 'SELL' | 'HOLD'
  paper_eligibility: 'Enabled' | 'Disabled'
  paper_position: {
    quantity: number
    average_price: number | null
    last_price: number | null
    unrealized_pnl: number
  } | null
  has_position: boolean
  paper_pnl: {
    realized: number
    unrealized: number
    gross_total: number
    label: string
  }
  last_evaluation: {
    status: string
    timestamp: string | null
  }
}

export interface CandidateUniverseResponse {
  status: string
  total_candidates: number
  total_realized_pnl: number
  total_unrealized_pnl: number
  total_gross_pnl: number
  candidates: CandidateItem[]
}

export interface DatabaseMonitoringStats {
  db_size_bytes: number
  db_size_mb: number
  wal_size_bytes: number
  wal_size_mb: number
  shm_size_bytes: number
  raw_market_tick_count: number
  oldest_tick_timestamp: string | null
  newest_tick_timestamp: string | null
  candle_count: number
  live_candle_count: number
  historical_candle_count: number
  paper_trade_count: number
  open_position_count: number
  last_cleanup: {
    status: string
    timestamp: string
    retention_days: number
    cutoff_utc: string
    deleted_rows: number
    initial_ticks: number
    remaining_ticks: number
    duration_seconds: number
    db_size_before_mb: number
    db_size_after_mb: number
    wal_checkpoint: boolean
    error: string | null
  } | null
  retention_policy_days: number
  error: string | null
}

export interface CleanupResult {
  status: string
  message?: string
  timestamp: string
  retention_days: number
  cutoff_utc: string
  deleted_rows: number
  initial_ticks: number
  remaining_ticks: number
  duration_seconds: number
  db_size_before_mb: number
  db_size_after_mb: number
  wal_checkpoint: boolean
  error: string | null
}

export interface IntradayAccountInfo {
  account_id: string
  initial_capital: number
  current_cash: number
  allocated_margin: number
  total_equity: number
  gross_realized_pnl: number
  total_charges: number
  net_realized_pnl: number
  gross_unrealized_pnl: number
  estimated_open_charges: number
  net_unrealized_pnl: number
  today_net_pnl: number
  trades_count_today: number
  circuit_breaker_tripped: boolean
  circuit_breaker_limit: number
}

export interface IntradaySummary {
  open_positions_count: number
  closed_trades_today: number
  winning_trades: number
  losing_trades: number
  win_rate_pct: number
}

export interface IntradayStatusResponse {
  running: boolean
  mode: string
  started_at: string | null
  uptime_seconds: number
  time_status: 'ACTIVE_ENTRY' | 'ENTRY_CLOSED' | 'POST_SQUARE_OFF' | 'WEEKEND_CLOSED' | string
  current_time_ist: string
  entry_window_active: boolean
  entry_window_reason: string
  square_off_scheduled: string
  square_off_due: boolean
  account: IntradayAccountInfo
  summary: IntradaySummary
}

export interface IntradayScannerItem {
  symbol: string
  name: string
  series: string
  token: string
  tick_size: number
  eligible: boolean
  reason: string
  ltp: number | null
  tick_age: number | null
  tick_status: string | null
  ema_20: number | null
  ema_50: number | null
  vwap: number | null
  rsi: number | null
  signal: 'BUY' | 'HOLD' | 'EXCLUDED' | string
  signal_reason: string
  stop_loss: number | null
  target: number | null
}

export interface IntradayPositionItem {
  id: number
  symbol: string
  side: string
  quantity: number
  entry_price: number
  current_price: number
  stop_loss: number
  target: number
  allocated_margin: number
  unrealized_pnl: number
  estimated_charges: number
  net_unrealized_pnl: number
  status: string
  entry_time: string | null
  updated_at: string | null
}

export interface IntradayTradeItem {
  id: number
  symbol: string
  side: string
  quantity: number
  entry_price: number | null
  exit_price: number | null
  price: number
  trade_value: number
  gross_pnl: number
  brokerage: number
  stt: number
  exchange_charges: number
  gst: number
  sebi_charges: number
  stamp_duty: number
  slippage_cost: number
  total_charges: number
  net_pnl: number
  exit_reason: string | null
  strategy: string
  status: string
  executed_at: string
}

export interface IntradayEventItem {
  id: number
  level: string
  source: string
  message: string
  created_at: string
}

export interface IntradayCostsBreakdown {
  buy_turnover: number
  sell_turnover: number
  total_turnover: number
  brokerage_buy: number
  brokerage_sell: number
  brokerage: number
  stt: number
  exchange_charges: number
  sebi_charges: number
  gst: number
  stamp_duty: number
  slippage_cost: number
  total_charges: number
  gross_pnl: number
  net_pnl: number
}



export interface ResearchObserverStatus {
  research_only: boolean
  banner: string
  observer_status: string
  running: boolean
  pid: number | null
  auto_start: boolean
  strategy_version: string
  current_time_ist: string
  started_at_ist: string | null
  last_heartbeat_ist: string | null
  last_poll_ist: string | null
  last_error: string | null
  feed: {
    connected: boolean
    status: string
    ws_lock_pid: number | null
    ws_lock_alive: boolean
    last_tick_timestamp_ist: string | null
    tick_age_seconds: number | null
    reason: string
  }
  approved_symbols_count: number
  approved_symbols: string[]
  safety_guarantees: {
    intraday_engine_coupled: boolean
    paper_positions_created: boolean
    broker_orders_disabled: boolean
    production_db_read_only: boolean
    observer_db_path: string
  }
}

export interface ResearchObserverSignalItem {
  id: number
  observation_timestamp_ist: string
  symbol: string
  signal_type: string
  reference_price: number | null
  proposed_entry: number | null
  proposed_stop_loss: number | null
  proposed_target: number | null
  ema20: number | null
  ema50: number | null
  rsi14: number | null
  macd: number | null
  vwap: number | null
  volume: number | null
  buying_pressure_proxy: number | null
  selling_pressure_proxy: number | null
  estimated_net_rr: number | null
  market_data_age_seconds: number | null
  candle_timestamp: string
  accepted: number
  rejection_reason: string | null
  strategy_version: string
  proposed_quantity: number
  latest_tracking_timestamp_ist: string | null
  latest_tracked_ltp: number | null
  mfe: number | null
  mae: number | null
  target_touched: number | null
  stop_loss_touched: number | null
  time_elapsed_minutes: number | null
  tracking_status: string | null
  hypothetical_net_pnl: number | null
  estimated_charges: number | null
}

export interface ResearchObserverMetrics {
  research_only?: boolean
  date_ist: string
  signals_detected_today: number
  accepted_signals_today: number
  rejected_signals_today: number
  accepted_signals_total: number
  active_signal_tracking: number
  resolved_outcomes_total: number
  target_hit_count: number
  sl_hit_count: number
  ambiguous_count: number
  session_ended_count: number
  target_hit_pct: number
  sl_hit_pct: number
  avg_mfe: number
  avg_mae: number
  net_hypothetical_pnl: number
  estimated_total_charges: number
  rejection_reasons: Array<{ reason: string; count: number }>
}

export interface ResearchObserverEventItem {
  id: number
  timestamp_ist: string
  event_type: string
  symbol: string | null
  message: string
  severity: string
}
