import { useCallback, useEffect, useState } from 'react'
import { Eye, RefreshCw, ShieldCheck, Activity, AlertTriangle } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { StatCard } from '@/components/StatCard'
import { StatusPill } from '@/components/StatusPill'
import {
  fetchObserverEvents,
  fetchObserverMetrics,
  fetchObserverSignals,
  fetchObserverStatus,
} from '@/lib/api'
import { formatINR, formatPnl, formatTime, pnlClass } from '@/lib/format'
import type {
  ResearchObserverEventItem,
  ResearchObserverMetrics,
  ResearchObserverSignalItem,
  ResearchObserverStatus,
} from '@/lib/types'

export default function SignalObserver() {
  const [status, setStatus] = useState<ResearchObserverStatus | null>(null)
  const [metrics, setMetrics] = useState<ResearchObserverMetrics | null>(null)
  const [signals, setSignals] = useState<ResearchObserverSignalItem[]>([])
  const [events, setEvents] = useState<ResearchObserverEventItem[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)

  const loadData = useCallback(async () => {
    try {
      const [s, m, sigRes, evRes] = await Promise.all([
        fetchObserverStatus(),
        fetchObserverMetrics(),
        fetchObserverSignals(200),
        fetchObserverEvents(50),
      ])
      setStatus(s)
      setMetrics(m)
      setSignals(sigRes.signals ?? [])
      setEvents(evRes.events ?? [])
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load observer telemetry')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadData()
    const timer = window.setInterval(() => {
      void loadData()
    }, 10000)
    return () => window.clearInterval(timer)
  }, [loadData])

  const activeTracked = signals.filter((s) => s.accepted === 1 && (s.tracking_status ?? 'ACTIVE') === 'ACTIVE')

  return (
    <div className="space-y-6">
      {/* Header + Strict Research-Only Banner */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-full bg-primary/15">
              <Eye className="h-4 w-4 text-primary" aria-hidden />
            </span>
            <h1 className="font-mono text-lg font-bold tracking-tight sm:text-xl">
              LIVE SIGNAL OBSERVER â€” RESEARCH ONLY
            </h1>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            Isolated forward-validation observer Â· Strategy baseline:{' '}
            <span className="font-mono text-foreground">{status?.strategy_version ?? 'B0_Phase2_Baseline_Observer_v1'}</span>
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadData()}
          className="inline-flex min-h-9 items-center gap-2 self-start rounded-lg border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden />
          Refresh
        </button>
      </div>

      <Card className="border-warn/40 bg-warn/10 px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold tracking-wide text-warn">
            <ShieldCheck className="h-4 w-4 shrink-0" aria-hidden />
            <span>{status?.banner ?? 'RESEARCH ONLY â€” NO TRADES ARE EXECUTED'}</span>
          </div>
          <span className="font-mono text-[11px] text-muted-foreground">
            Auto-start: DISABLED Â· Prod DB: READ-ONLY Â· Intraday Engine: ISOLATED
          </span>
        </div>
      </Card>

      {error && (
        <Card className="border-down/40 bg-down/10 px-4 py-3 text-xs text-down">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />
            <span>{error}</span>
          </div>
        </Card>
      )}

      {/* Telemetry Status Strip */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <StatCard
          label="Observer Status"
          value={
            <StatusPill tone={status?.running ? 'green' : 'amber'} pulse={Boolean(status?.running)}>
              {status?.observer_status ?? 'UNKNOWN'}
            </StatusPill>
          }
          sub={status?.running ? `PID ${status.pid}` : 'Started manually via CLI / authenticated admin'}
          mono={false}
        />
        <StatCard
          label="LIVE Feed Status"
          value={
            <StatusPill tone={status?.feed.connected ? 'green' : 'red'} pulse={Boolean(status?.feed.connected)}>
              {status?.feed.status ?? 'UNKNOWN'}
            </StatusPill>
          }
          sub={`WS Lock PID ${status?.feed.ws_lock_pid ?? 'â€”'}`}
          mono={false}
        />
        <StatCard
          label="Last Tick (IST)"
          value={formatTime(status?.feed.last_tick_timestamp_ist)}
          sub={status?.feed.last_tick_timestamp_ist ? 'Shared collector stream' : 'Awaiting ticks'}
        />
        <StatCard
          label="Tick Freshness"
          value={status?.feed.tick_age_seconds != null ? `${status.feed.tick_age_seconds.toFixed(1)}s` : 'â€”'}
          tone={status?.feed.tick_age_seconds != null && status.feed.tick_age_seconds <= 5 ? 'up' : 'neutral'}
          sub="Threshold <= 5.0s for signal entry"
        />
        <StatCard
          label="Approved Symbols"
          value={status?.approved_symbols_count ?? 0}
          sub="Eligible NSE Cash EQ universe"
        />
      </div>

      {/* Signal & Forward Outcome Metrics */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <StatCard label="Signals Today" value={metrics?.signals_detected_today ?? 0} sub={`Date: ${metrics?.date_ist ?? 'â€”'}`} />
        <StatCard label="Accepted Signals" value={metrics?.accepted_signals_today ?? 0} tone="up" sub={`Cumulative: ${metrics?.accepted_signals_total ?? 0}`} />
        <StatCard label="Rejected Signals" value={metrics?.rejected_signals_today ?? 0} tone="down" sub="Blocked by strategy/data gates" />
        <StatCard label="Active Tracking" value={metrics?.active_signal_tracking ?? 0} sub="Open hypothetical follow-ups" />
        <StatCard label="Target Hit %" value={`${(metrics?.target_hit_pct ?? 0).toFixed(1)}%`} tone="up" sub={`${metrics?.target_hit_count ?? 0} hits / ${metrics?.resolved_outcomes_total ?? 0} resolved`} />
        <StatCard label="SL Hit %" value={`${(metrics?.sl_hit_pct ?? 0).toFixed(1)}%`} tone="down" sub={`${metrics?.sl_hit_count ?? 0} SL Â· ${metrics?.ambiguous_count ?? 0} ambiguous`} />
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <StatCard label="Average MFE (per share)" value={formatINR(metrics?.avg_mfe ?? 0)} tone="up" sub="Maximum favorable excursion" />
        <StatCard label="Average MAE (per share)" value={formatINR(metrics?.avg_mae ?? 0)} tone="down" sub="Maximum adverse excursion" />
        <StatCard
          label="Hypothetical Net Result"
          value={formatPnl(metrics?.net_hypothetical_pnl ?? 0)}
          tone={(metrics?.net_hypothetical_pnl ?? 0) >= 0 ? 'up' : 'down'}
          sub={`After est. costs: ${formatINR(metrics?.estimated_total_charges ?? 0)} (RESEARCH ONLY)`}
        />
      </div>

      {/* Rejection Reasons + Active Tracking */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card className="p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
              Rejection Reasons Today
            </h2>
            <span className="font-mono text-xs text-muted-foreground">
              {metrics?.rejected_signals_today ?? 0} rejected
            </span>
          </div>
          {!metrics || metrics.rejection_reasons.length === 0 ? (
            <p className="text-xs text-muted-foreground">No rejected observations recorded for {metrics?.date_ist ?? 'today'} yet.</p>
          ) : (
            <ul className="space-y-2 max-h-72 overflow-y-auto pr-1">
              {metrics.rejection_reasons.map((item) => (
                <li key={item.reason} className="flex items-start justify-between gap-3 rounded-md border border-border/60 bg-muted/20 px-3 py-2 text-xs">
                  <span className="text-foreground/90">{item.reason}</span>
                  <span className="shrink-0 rounded bg-muted px-2 py-0.5 font-mono font-semibold">{item.count}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-muted-foreground">
              <Activity className="h-4 w-4 text-primary" aria-hidden />
              Active Signal Tracking
            </h2>
            <span className="font-mono text-xs text-muted-foreground">{activeTracked.length} active</span>
          </div>
          {activeTracked.length === 0 ? (
            <p className="text-xs text-muted-foreground">No active accepted signals are currently being tracked.</p>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Symbol</TableHead>
                    <TableHead className="text-right">Entry Ref</TableHead>
                    <TableHead className="text-right">LTP</TableHead>
                    <TableHead className="text-right">SL / Target</TableHead>
                    <TableHead className="text-right">MFE / MAE</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {activeTracked.map((s) => (
                    <TableRow key={s.id}>
                      <TableCell className="font-mono font-semibold">{s.symbol}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(s.proposed_entry ?? s.reference_price)}</TableCell>
                      <TableCell className="text-right font-mono">{formatINR(s.latest_tracked_ltp)}</TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatINR(s.proposed_stop_loss)} / {formatINR(s.proposed_target)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        <span className="text-up">+{formatINR(s.mfe ?? 0)}</span> / <span className="text-down">-{formatINR(s.mae ?? 0)}</span>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </Card>
      </div>

      {/* Recent Observations Table */}
      <Card className="p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
            Recent Signal Observations (Research Database)
          </h2>
          <span className="text-[11px] text-muted-foreground">
            Pressure proxy = candle CLV + tick flow estimate (not order-book depth)
          </span>
        </div>
        {signals.length === 0 ? (
          <p className="text-xs text-muted-foreground">No research signal observations logged yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Time (IST)</TableHead>
                  <TableHead>Symbol</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead className="text-right">Ref / Entry</TableHead>
                  <TableHead className="text-right">SL / Target</TableHead>
                  <TableHead className="text-right">RSI</TableHead>
                  <TableHead className="text-right">Proxy B/S%</TableHead>
                  <TableHead>Outcome</TableHead>
                  <TableHead className="text-right">Hyp. Net PnL</TableHead>
                  <TableHead>Rejection Reason</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {signals.slice(0, 50).map((s) => (
                  <TableRow key={s.id}>
                    <TableCell className="whitespace-nowrap font-mono text-xs">{formatTime(s.observation_timestamp_ist)}</TableCell>
                    <TableCell className="font-mono font-semibold">{s.symbol}</TableCell>
                    <TableCell>
                      <StatusPill tone={s.accepted === 1 ? 'green' : 'gray'}>
                        {s.accepted === 1 ? 'ACCEPTED BUY' : 'REJECTED'}
                      </StatusPill>
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {formatINR(s.proposed_entry ?? s.reference_price)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {formatINR(s.proposed_stop_loss)} / {formatINR(s.proposed_target)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">{s.rsi14 != null ? s.rsi14.toFixed(1) : 'â€”'}</TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {s.buying_pressure_proxy != null ? `${s.buying_pressure_proxy.toFixed(0)}/${(s.selling_pressure_proxy ?? 0).toFixed(0)}` : 'â€”'}
                    </TableCell>
                    <TableCell>
                      {s.accepted === 1 ? (
                        <StatusPill
                          tone={
                            s.tracking_status === 'TARGET_HIT'
                              ? 'green'
                              : s.tracking_status === 'SL_HIT'
                                ? 'red'
                                : s.tracking_status === 'AMBIGUOUS'
                                  ? 'amber'
                                  : 'gray'
                          }
                        >
                          {s.tracking_status ?? 'ACTIVE'}
                        </StatusPill>
                      ) : (
                        <span className="text-xs text-muted-foreground">â€”</span>
                      )}
                    </TableCell>
                    <TableCell className={`text-right font-mono text-xs ${pnlClass(s.hypothetical_net_pnl)}`}>
                      {s.hypothetical_net_pnl != null ? formatPnl(s.hypothetical_net_pnl) : 'â€”'}
                    </TableCell>
                    <TableCell className="max-w-xs truncate text-xs text-muted-foreground" title={s.rejection_reason ?? ''}>
                      {s.rejection_reason ?? 'All baseline gates passed'}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </Card>

      {/* Observer Events */}
      <Card className="p-4">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-muted-foreground">
          Observer Events
        </h2>
        {events.length === 0 ? (
          <p className="text-xs text-muted-foreground">No observer events recorded yet.</p>
        ) : (
          <ul className="max-h-60 space-y-1 overflow-y-auto">
            {events.map((e) => (
              <li key={e.id} className="flex items-start justify-between gap-3 rounded px-2 py-1.5 text-xs hover:bg-muted/40">
                <div className="flex items-center gap-2">
                  <StatusPill tone={e.severity === 'ERROR' ? 'red' : e.severity === 'WARN' ? 'amber' : 'gray'}>
                    {e.event_type}
                  </StatusPill>
                  {e.symbol && <span className="font-mono font-semibold">{e.symbol}</span>}
                  <span className="text-foreground/90">{e.message}</span>
                </div>
                <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{formatTime(e.timestamp_ist)}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
