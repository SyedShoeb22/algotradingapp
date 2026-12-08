import { useEffect, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  Calculator,
  CheckCircle2,
  Clock,
  Play,
  RefreshCw,
  Shield,
  ShieldAlert,
  Square,
  XCircle,
  Zap,
} from 'lucide-react'
import { Card } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { StatCard } from '@/components/StatCard'
import {
  calculateIntradayCostsApi,
  fetchIntradayEvents,
  fetchIntradayPositions,
  fetchIntradayScanner,
  fetchIntradayStatus,
  fetchIntradayTrades,
  squareOffIntraday,
  startIntradayEngine,
  stopIntradayEngine,
} from '@/lib/api'
import { formatINR, formatPnl, formatTime, pnlClass } from '@/lib/format'
import type {
  IntradayCostsBreakdown,
  IntradayEventItem,
  IntradayPositionItem,
  IntradayScannerItem,
  IntradayStatusResponse,
  IntradayTradeItem,
} from '@/lib/types'

export default function Intraday() {
  const [status, setStatus] = useState<IntradayStatusResponse | null>(null)
  const [scanner, setScanner] = useState<IntradayScannerItem[]>([])
  const [positions, setPositions] = useState<IntradayPositionItem[]>([])
  const [trades, setTrades] = useState<IntradayTradeItem[]>([])
  const [events, setEvents] = useState<IntradayEventItem[]>([])
  const [actionLoading, setActionLoading] = useState<string | null>(null)
  const [actionMessage, setActionMessage] = useState<{ text: string; type: 'success' | 'error' } | null>(null)

  // Cost calculator interactive state
  const [calcBuy, setCalcBuy] = useState<number>(3000)
  const [calcSell, setCalcSell] = useState<number>(3025)
  const [calcQty, setCalcQty] = useState<number>(10)
  const [calcResult, setCalcResult] = useState<IntradayCostsBreakdown | null>(null)
  const [showCalculator, setShowCalculator] = useState<boolean>(false)

  const loadData = async () => {
    try {
      const [s, sc, pos, tr, ev] = await Promise.all([
        fetchIntradayStatus().catch(() => null),
        fetchIntradayScanner().catch(() => []),
        fetchIntradayPositions().catch(() => []),
        fetchIntradayTrades(50).catch(() => []),
        fetchIntradayEvents(30).catch(() => []),
      ])
      if (s) setStatus(s)
      setScanner(sc)
      setPositions(pos)
      setTrades(tr)
      setEvents(ev)
    } catch {
      // ignore
    }
  }

  useEffect(() => {
    void loadData()
    const timer = setInterval(() => {
      void loadData()
    }, 4000)
    return () => clearInterval(timer)
  }, [])

  // Interactive cost calculator effect
  useEffect(() => {
    if (calcBuy > 0 && calcSell > 0 && calcQty > 0) {
      calculateIntradayCostsApi(calcBuy, calcSell, calcQty)
        .then(setCalcResult)
        .catch(() => setCalcResult(null))
    }
  }, [calcBuy, calcSell, calcQty])

  const handleStart = async () => {
    setActionLoading('start')
    setActionMessage(null)
    try {
      const res = await startIntradayEngine()
      setActionMessage({ text: res.message || 'Intraday Engine started.', type: 'success' })
      await loadData()
    } catch (e: any) {
      setActionMessage({ text: e.message || 'Failed to start intraday engine.', type: 'error' })
    } finally {
      setActionLoading(null)
    }
  }

  const handleStop = async () => {
    setActionLoading('stop')
    setActionMessage(null)
    try {
      const res = await stopIntradayEngine()
      setActionMessage({ text: res.message || 'Intraday Engine stopped.', type: 'success' })
      await loadData()
    } catch (e: any) {
      setActionMessage({ text: e.message || 'Failed to stop intraday engine.', type: 'error' })
    } finally {
      setActionLoading(null)
    }
  }

  const handleSquareOff = async (symbol?: string) => {
    const label = symbol ? symbol : 'all open positions'
    if (!confirm(`Are you sure you want to manually square off ${label}?`)) return
    setActionLoading(symbol || 'squareoff-all')
    setActionMessage(null)
    try {
      const res = await squareOffIntraday(symbol)
      setActionMessage({
        text: `Square-off completed: ${res.closed_positions?.length || 0} position(s) closed.`,
        type: 'success',
      })
      await loadData()
    } catch (e: any) {
      setActionMessage({ text: e.message || 'Failed to square off.', type: 'error' })
    } finally {
      setActionLoading(null)
    }
  }

  const isRunning = status?.running ?? false
  const account = status?.account
  const summary = status?.summary

  return (
    <div className="space-y-6">
      {/* Header Banner */}
      <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold tracking-tight">Intraday Trading Desk</h1>
            <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-semibold text-primary">
              LIVE DATA · PAPER EXECUTION
            </span>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Dedicated virtual capital (₹1,00,000) pool. Enforces 0.5% risk/trade, 2% daily loss limit,
            and mandatory 15:15 IST auto square-off. Real broker orders are permanently disabled.
          </p>
        </div>

        {/* Engine Controls */}
        <div className="flex flex-wrap items-center gap-2">
          {isRunning ? (
            <button
              onClick={handleStop}
              disabled={actionLoading !== null}
              className="inline-flex items-center gap-1.5 rounded-lg bg-destructive px-3.5 py-2 text-xs font-semibold text-destructive-foreground shadow hover:bg-destructive/90 disabled:opacity-50"
            >
              <Square className="h-3.5 w-3.5" />
              {actionLoading === 'stop' ? 'Stopping...' : 'Stop Intraday Engine'}
            </button>
          ) : (
            <button
              onClick={handleStart}
              disabled={actionLoading !== null}
              className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3.5 py-2 text-xs font-semibold text-primary-foreground shadow hover:bg-primary/90 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {actionLoading === 'start' ? 'Starting...' : 'Start Intraday Engine'}
            </button>
          )}

          <button
            onClick={() => handleSquareOff()}
            disabled={positions.length === 0 || actionLoading !== null}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-card px-3.5 py-2 text-xs font-medium text-foreground hover:bg-accent disabled:opacity-40"
          >
            <ShieldAlert className="h-3.5 w-3.5 text-warn" />
            Square Off All ({positions.length})
          </button>

          <button
            onClick={() => loadData()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-card p-2 text-xs font-medium text-foreground hover:bg-accent"
            title="Refresh data"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Action Notification */}
      {actionMessage && (
        <div
          className={`flex items-center gap-2 rounded-lg border px-4 py-2.5 text-xs font-medium ${
            actionMessage.type === 'success'
              ? 'border-up/30 bg-up/10 text-up'
              : 'border-destructive/30 bg-destructive/10 text-destructive'
          }`}
        >
          {actionMessage.type === 'success' ? <CheckCircle2 className="h-4 w-4 shrink-0" /> : <AlertTriangle className="h-4 w-4 shrink-0" />}
          {actionMessage.text}
        </div>
      )}

      {/* Operational State Banner */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {/* Engine Status */}
        <Card className="flex items-center gap-3 p-3.5">
          <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${isRunning ? 'bg-up/15 text-up' : 'bg-muted text-muted-foreground'}`}>
            <Activity className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-medium text-muted-foreground">Engine Status</p>
            <div className="flex items-center gap-1.5">
              <span className={`inline-block h-2 w-2 rounded-full ${isRunning ? 'bg-up animate-pulse' : 'bg-muted-foreground'}`} />
              <p className="font-mono text-sm font-semibold">{isRunning ? 'RUNNING' : 'STOPPED'}</p>
            </div>
          </div>
        </Card>

        {/* Time Window */}
        <Card className="flex items-center gap-3 p-3.5">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary">
            <Clock className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-medium text-muted-foreground">Entry Window</p>
            <p className="font-mono text-xs font-semibold">
              {status?.entry_window_active ? (
                <span className="text-up">ACTIVE (09:20–14:45 IST)</span>
              ) : (
                <span className="text-muted-foreground">CLOSED ({status?.time_status})</span>
              )}
            </p>
          </div>
        </Card>

        {/* Auto Square-Off Countdown */}
        <Card className="flex items-center gap-3 p-3.5">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-warn/15 text-warn">
            <Shield className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-medium text-muted-foreground">Mandatory Square-Off</p>
            <p className="font-mono text-xs font-semibold">
              {status?.square_off_due ? (
                <span className="text-warn">TRIGGERED (15:15 IST)</span>
              ) : (
                <span>15:15:00 IST (Scheduled)</span>
              )}
            </p>
          </div>
        </Card>

        {/* Daily Circuit Breaker */}
        <Card className="flex items-center gap-3 p-3.5">
          <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${account?.circuit_breaker_tripped ? 'bg-destructive/15 text-destructive' : 'bg-up/15 text-up'}`}>
            <Zap className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-medium text-muted-foreground">Circuit Breaker (2% Max)</p>
            <p className="font-mono text-xs font-semibold">
              {account?.circuit_breaker_tripped ? (
                <span className="text-destructive">TRIPPED (-₹2,000 limit)</span>
              ) : (
                <span className="text-up">NORMAL (Cap: ₹2,000)</span>
              )}
            </p>
          </div>
        </Card>
      </div>

      {/* Account Metrics StatCards */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <StatCard label="Initial Capital" value={formatINR(account?.initial_capital ?? 100000, 0)} />
        <StatCard label="Available Cash" value={formatINR(account?.current_cash ?? 100000)} />
        <StatCard label="Allocated Margin" value={formatINR(account?.allocated_margin ?? 0)} />
        <StatCard
          label="Today's Net P&L"
          value={formatPnl(account?.today_net_pnl ?? 0)}
          tone={(account?.today_net_pnl ?? 0) >= 0 ? 'up' : 'down'}
        />
        <StatCard
          label="Realized Gross P&L"
          value={formatPnl(account?.gross_realized_pnl ?? 0)}
          tone={(account?.gross_realized_pnl ?? 0) >= 0 ? 'up' : 'down'}
        />
        <StatCard
          label="Win Rate"
          value={summary ? `${summary.win_rate_pct}% (${summary.closed_trades_today} closed)` : '0% (0 closed)'}
        />
      </div>

      {/* Section 1: Active Open Positions */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
              Active Intraday Positions ({positions.length} / 3)
            </h2>
            <span className="text-xs text-muted-foreground">· Max 3 open positions allowed</span>
          </div>
        </div>

        <Card className="overflow-hidden">
          {positions.length === 0 ? (
            <div className="flex flex-col items-center justify-center p-8 text-center">
              <Shield className="h-8 w-8 text-muted-foreground/40 mb-2" />
              <p className="text-sm font-medium text-muted-foreground">No active intraday positions.</p>
              <p className="text-xs text-muted-foreground/80 mt-0.5">
                Eligible candidate stocks are scanned continuously during the 09:20–14:45 IST window.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Symbol</TableHead>
                    <TableHead>Side</TableHead>
                    <TableHead className="text-right">Qty</TableHead>
                    <TableHead className="text-right">Entry Price</TableHead>
                    <TableHead className="text-right">Current LTP</TableHead>
                    <TableHead className="text-right">Stop Loss</TableHead>
                    <TableHead className="text-right">Target</TableHead>
                    <TableHead className="text-right">Allocated Margin</TableHead>
                    <TableHead className="text-right">Unrealized Gross</TableHead>
                    <TableHead className="text-right">Est. Charges</TableHead>
                    <TableHead className="text-right">Net Unrealized</TableHead>
                    <TableHead className="text-right">Action</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {positions.map((p) => (
                    <TableRow key={p.id}>
                      <TableCell className="font-mono font-medium">{p.symbol}</TableCell>
                      <TableCell>
                        <span className="rounded bg-up/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-up">
                          {p.side}
                        </span>
                      </TableCell>
                      <TableCell className="text-right font-mono">{p.quantity}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(p.entry_price)}</TableCell>
                      <TableCell className="text-right font-mono font-semibold">{formatINR(p.current_price)}</TableCell>
                      <TableCell className="text-right font-mono text-destructive">{formatINR(p.stop_loss)}</TableCell>
                      <TableCell className="text-right font-mono text-up">{formatINR(p.target)}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(p.allocated_margin)}</TableCell>
                      <TableCell className={`text-right font-mono ${pnlClass(p.unrealized_pnl)}`}>
                        {formatPnl(p.unrealized_pnl)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {formatINR(p.estimated_charges)}
                      </TableCell>
                      <TableCell className={`text-right font-mono font-semibold ${pnlClass(p.net_unrealized_pnl)}`}>
                        {formatPnl(p.net_unrealized_pnl)}
                      </TableCell>
                      <TableCell className="text-right">
                        <button
                          onClick={() => handleSquareOff(p.symbol)}
                          disabled={actionLoading !== null}
                          className="rounded border border-border bg-card px-2.5 py-1 text-xs font-medium text-foreground hover:bg-accent disabled:opacity-50"
                        >
                          Square Off
                        </button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </Card>
      </section>

      {/* Section 2: Candidate Intraday Scanner */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
              Candidate Universe Intraday Scanner ({scanner.length} Stocks)
            </h2>
            <p className="text-xs text-muted-foreground">
              Evaluates 5-minute EMA(20/50), VWAP, RSI(14), and Volume participation. Excludes Trade-for-Trade (BE series).
            </p>
          </div>
        </div>

        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Symbol / Name</TableHead>
                  <TableHead>Series</TableHead>
                  <TableHead>Eligibility</TableHead>
                  <TableHead className="text-right">Live LTP</TableHead>
                  <TableHead className="text-right">EMA 20</TableHead>
                  <TableHead className="text-right">EMA 50</TableHead>
                  <TableHead className="text-right">VWAP</TableHead>
                  <TableHead className="text-right">RSI (14)</TableHead>
                  <TableHead>Signal</TableHead>
                  <TableHead>Diagnostic / Setup Reason</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {scanner.map((item) => (
                  <TableRow key={item.symbol} className={!item.eligible ? 'opacity-70 bg-muted/20' : ''}>
                    <TableCell>
                      <div className="font-mono font-medium">{item.symbol}</div>
                      <div className="text-[11px] text-muted-foreground">{item.name}</div>
                    </TableCell>
                    <TableCell>
                      <span className="font-mono text-xs">{item.series}</span>
                    </TableCell>
                    <TableCell>
                      {item.eligible ? (
                        <span className="inline-flex items-center gap-1 rounded bg-up/15 px-2 py-0.5 text-[11px] font-medium text-up">
                          <CheckCircle2 className="h-3 w-3" /> Eligible
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 rounded bg-warn/15 px-2 py-0.5 text-[11px] font-medium text-warn" title={item.reason}>
                          <XCircle className="h-3 w-3" /> Excluded ({item.series})
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatINR(item.ltp)}
                    </TableCell>
                    <TableCell className="text-right font-mono">{item.ema_20 ? formatINR(item.ema_20) : '—'}</TableCell>
                    <TableCell className="text-right font-mono">{item.ema_50 ? formatINR(item.ema_50) : '—'}</TableCell>
                    <TableCell className="text-right font-mono">{item.vwap ? formatINR(item.vwap) : '—'}</TableCell>
                    <TableCell className="text-right font-mono">
                      {item.rsi !== null ? (
                        <span className={item.rsi >= 52 && item.rsi <= 68 ? 'font-semibold text-up' : ''}>
                          {item.rsi.toFixed(1)}
                        </span>
                      ) : (
                        '—'
                      )}
                    </TableCell>
                    <TableCell>
                      {item.signal === 'BUY' ? (
                        <span className="rounded bg-up px-2 py-0.5 font-mono text-[11px] font-bold text-up-foreground">
                          BUY
                        </span>
                      ) : item.signal === 'EXCLUDED' ? (
                        <span className="rounded bg-muted px-2 py-0.5 font-mono text-[11px] font-medium text-muted-foreground">
                          EXCLUDED
                        </span>
                      ) : (
                        <span className="rounded bg-muted/60 px-2 py-0.5 font-mono text-[11px] font-medium text-muted-foreground">
                          HOLD
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="max-w-xs text-xs text-muted-foreground truncate" title={item.signal_reason}>
                      {item.signal_reason || '—'}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </Card>
      </section>

      {/* Section 3: Executed Trades History with Full Indian Cost Breakdown */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
              Executed Trades History ({trades.length})
            </h2>
            <p className="text-xs text-muted-foreground">
              Itemized charges: Brokerage (₹20 cap), STT (0.025% on sell), Exchange charges (0.00297%), GST (18%), Stamp duty (0.003%), Slippage (2 bps).
            </p>
          </div>
        </div>

        <Card className="overflow-hidden">
          {trades.length === 0 ? (
            <div className="flex flex-col items-center justify-center p-8 text-center">
              <Activity className="h-8 w-8 text-muted-foreground/40 mb-2" />
              <p className="text-sm font-medium text-muted-foreground">No executed trades yet.</p>
              <p className="text-xs text-muted-foreground/80 mt-0.5">
                Completed paper trades and closing round-trips will appear here with full statutory cost breakdowns.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Executed At</TableHead>
                    <TableHead>Symbol</TableHead>
                    <TableHead>Side</TableHead>
                    <TableHead className="text-right">Qty</TableHead>
                    <TableHead className="text-right">Exec Price</TableHead>
                    <TableHead className="text-right">Turnover</TableHead>
                    <TableHead className="text-right">Gross P&L</TableHead>
                    <TableHead className="text-right">Brokerage</TableHead>
                    <TableHead className="text-right">STT</TableHead>
                    <TableHead className="text-right">GST+Exch</TableHead>
                    <TableHead className="text-right">Slippage</TableHead>
                    <TableHead className="text-right">Total Costs</TableHead>
                    <TableHead className="text-right">Net P&L</TableHead>
                    <TableHead>Reason</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {trades.map((t) => (
                    <TableRow key={t.id}>
                      <TableCell className="font-mono text-xs text-muted-foreground">
                        {formatTime(t.executed_at)}
                      </TableCell>
                      <TableCell className="font-mono font-medium">{t.symbol}</TableCell>
                      <TableCell>
                        <span
                          className={`rounded px-2 py-0.5 font-mono text-[11px] font-semibold ${
                            t.side === 'BUY' ? 'bg-up/15 text-up' : 'bg-destructive/15 text-destructive'
                          }`}
                        >
                          {t.side}
                        </span>
                      </TableCell>
                      <TableCell className="text-right font-mono">{t.quantity}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(t.price)}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(t.trade_value)}</TableCell>
                      <TableCell className={`text-right font-mono ${t.side === 'SELL' ? pnlClass(t.gross_pnl) : 'text-muted-foreground'}`}>
                        {t.side === 'SELL' ? formatPnl(t.gross_pnl) : '—'}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {t.side === 'SELL' ? formatINR(t.brokerage) : '—'}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {t.side === 'SELL' ? formatINR(t.stt) : '—'}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {t.side === 'SELL' ? formatINR(t.gst + t.exchange_charges) : '—'}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {t.side === 'SELL' ? formatINR(t.slippage_cost) : '—'}
                      </TableCell>
                      <TableCell className="text-right font-mono font-medium text-destructive">
                        {t.side === 'SELL' ? `-${formatINR(t.total_charges)}` : '—'}
                      </TableCell>
                      <TableCell className={`text-right font-mono font-bold ${t.side === 'SELL' ? pnlClass(t.net_pnl) : 'text-muted-foreground'}`}>
                        {t.side === 'SELL' ? formatPnl(t.net_pnl) : '—'}
                      </TableCell>
                      <TableCell className="text-xs">
                        {t.exit_reason ? (
                          <span className="rounded bg-accent px-1.5 py-0.5 text-[11px] font-mono">
                            {t.exit_reason}
                          </span>
                        ) : (
                          'ENTRY'
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </Card>
      </section>

      {/* Section 4: Indian Equity Intraday Cost Calculator */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <button
            onClick={() => setShowCalculator(!showCalculator)}
            className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-muted-foreground hover:text-foreground"
          >
            <Calculator className="h-4 w-4" />
            Indian Equity Intraday Cost Simulator {showCalculator ? '(Hide)' : '(Show)'}
          </button>
        </div>

        {showCalculator && (
          <Card className="p-4 space-y-4">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div>
                <label className="text-xs font-medium text-muted-foreground">Buy Price (₹)</label>
                <input
                  type="number"
                  step="0.05"
                  value={calcBuy}
                  onChange={(e) => setCalcBuy(parseFloat(e.target.value) || 0)}
                  className="mt-1 w-full rounded-md border border-border bg-background px-3 py-1.5 font-mono text-sm"
                />
              </div>
              <div>
                <label className="text-xs font-medium text-muted-foreground">Sell Price (₹)</label>
                <input
                  type="number"
                  step="0.05"
                  value={calcSell}
                  onChange={(e) => setCalcSell(parseFloat(e.target.value) || 0)}
                  className="mt-1 w-full rounded-md border border-border bg-background px-3 py-1.5 font-mono text-sm"
                />
              </div>
              <div>
                <label className="text-xs font-medium text-muted-foreground">Quantity</label>
                <input
                  type="number"
                  step="1"
                  value={calcQty}
                  onChange={(e) => setCalcQty(parseInt(e.target.value, 10) || 0)}
                  className="mt-1 w-full rounded-md border border-border bg-background px-3 py-1.5 font-mono text-sm"
                />
              </div>
            </div>

            {calcResult && (
              <div className="rounded-lg bg-accent/40 p-3 grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7 text-xs">
                <div>
                  <p className="text-muted-foreground">Total Turnover</p>
                  <p className="font-mono font-semibold">{formatINR(calcResult.total_turnover)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Brokerage (₹20 cap)</p>
                  <p className="font-mono">{formatINR(calcResult.brokerage)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">STT (0.025% sell)</p>
                  <p className="font-mono">{formatINR(calcResult.stt)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Exchange + SEBI + GST</p>
                  <p className="font-mono">{formatINR(calcResult.exchange_charges + calcResult.sebi_charges + calcResult.gst)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Slippage (2 bps)</p>
                  <p className="font-mono">{formatINR(calcResult.slippage_cost)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Total Charges</p>
                  <p className="font-mono text-destructive font-semibold">-{formatINR(calcResult.total_charges)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Net P&L</p>
                  <p className={`font-mono font-bold ${pnlClass(calcResult.net_pnl)}`}>
                    {formatPnl(calcResult.net_pnl)}
                  </p>
                </div>
              </div>
            )}
          </Card>
        )}
      </section>

      {/* Section 5: Real-Time Audit Log & Events */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
          Intraday Engine Audit Events
        </h2>
        <Card className="overflow-hidden">
          <div className="max-h-64 overflow-y-auto divide-y divide-border">
            {events.length === 0 ? (
              <p className="p-4 text-xs text-muted-foreground">No intraday audit events recorded yet.</p>
            ) : (
              events.map((e) => (
                <div key={e.id} className="flex items-start gap-3 p-2.5 text-xs">
                  <span className="font-mono text-[11px] text-muted-foreground shrink-0">
                    {formatTime(e.created_at)}
                  </span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-mono font-semibold shrink-0 ${
                      e.level === 'ERROR'
                        ? 'bg-destructive/15 text-destructive'
                        : e.level === 'WARNING'
                        ? 'bg-warn/15 text-warn'
                        : 'bg-primary/15 text-primary'
                    }`}
                  >
                    {e.source}
                  </span>
                  <p className="text-foreground flex-1 break-words font-mono text-[11px]">
                    {e.message}
                  </p>
                </div>
              ))
            )}
          </div>
        </Card>
      </section>
    </div>
  )
}
