import { StatusPill } from '@/components/StatusPill'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { usePolling } from '@/hooks/usePolling'
import { fetchConfig, fetchDatabaseMonitoring, startEngine, stopEngine, triggerRetentionCleanup } from '@/lib/api'
import type { ConfigInfo, DatabaseMonitoringStats } from '@/lib/types'
import { CheckCircle2, Database, HardDrive, KeyRound, Pause, Play, RefreshCw, ShieldAlert, Trash2, XCircle } from 'lucide-react'
import { useState } from 'react'

const CLI_COMMANDS = [
  ['python3 -m app.main init-db', 'create or upgrade the database tables'],
  ['python3 -m app.main instruments', 'download the NSE scrip master (token map)'],
  ['python3 -m app.main resolve', 'resolve watchlist symbols to broker tokens'],
  ['python3 -m app.main import-history', 'back-fill recent candles for every symbol'],
  ['python3 -m app.main backtest -s SBIN-EQ', 'replay the strategy over stored candles'],
  ['python3 -m app.main run --simulate', 'headless engine with the simulated feed'],
  ['python3 -m app.main dashboard --simulate', 'engine + API + this dashboard on :8000'],
] as const

export default function Settings() {
  const config = usePolling<ConfigInfo>(() => fetchConfig(), 5000)
  const dbStats = usePolling<DatabaseMonitoringStats>(() => fetchDatabaseMonitoring(), 6000)
  const [busy, setBusy] = useState(false)
  const [cleaning, setCleaning] = useState(false)
  const [cleanupMessage, setCleanupMessage] = useState<string | null>(null)
  const data = config.data
  const stats = dbStats.data

  const toggleEngine = async () => {
    setBusy(true)
    try {
      if (data?.running) await stopEngine()
      else await startEngine(false)
      await config.refresh()
    } finally {
      setBusy(false)
    }
  }

  const handleCleanup = async () => {
    setCleaning(true)
    setCleanupMessage(null)
    try {
      const res = await triggerRetentionCleanup(7)
      if (res.status === 'SUCCESS') {
        setCleanupMessage(
          `Successfully cleaned up ${res.deleted_rows.toLocaleString()} old ticks in ${res.duration_seconds}s. Remaining: ${res.remaining_ticks.toLocaleString()}.`,
        )
      } else if (res.status === 'BUSY') {
        setCleanupMessage('Cleanup job already running in background.')
      } else {
        setCleanupMessage(`Cleanup finished: ${res.status} (${res.error ?? 'OK'})`)
      }
      await dbStats.refresh()
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err)
      setCleanupMessage(`Error: ${msg}`)
    } finally {
      setCleaning(false)
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Settings</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Engine mode, broker credentials and the built-in safety rails.
        </p>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card className="border-border bg-card">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Play className="h-4 w-4 text-primary" aria-hidden />
              Engine
            </CardTitle>
            <CardDescription>
              The engine runs the collector, candle builder and strategy loops in one process.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex items-center gap-3">
              <StatusPill tone={data?.running ? 'green' : 'gray'} pulse={data?.running}>
                {data ? data.mode : '…'}
              </StatusPill>
              <Button
                variant={data?.running ? 'outline' : 'default'}
                size="sm"
                disabled={busy}
                onClick={() => void toggleEngine()}
                className="min-h-10"
              >
                {data?.running ? (
                  <>
                    <Pause className="mr-1.5 h-4 w-4" aria-hidden /> Stop
                  </>
                ) : (
                  <>
                    <Play className="mr-1.5 h-4 w-4" aria-hidden /> Start
                  </>
                )}
              </Button>
            </div>
            <dl className="grid grid-cols-2 gap-3 text-sm">
              <div>
                <dt className="text-muted-foreground">Feed</dt>
                <dd className="font-mono">{data?.simulate ? 'simulated' : data?.running ? 'Angel One WebSocket' : '—'}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Execution</dt>
                <dd className="font-mono text-warn">paper only</dd>
              </div>
            </dl>
          </CardContent>
        </Card>

        <Card className="border-border bg-card">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound className="h-4 w-4 text-primary" aria-hidden />
              Angel One credentials
            </CardTitle>
            <CardDescription>
              Needed for live mode only. Copy <span className="font-mono">.env.example</span> to{' '}
              <span className="font-mono">.env</span> and fill in your API key, client code, PIN
              and TOTP secret.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="flex items-center gap-2 text-sm">
              {data?.angel_credentials_configured ? (
                <>
                  <CheckCircle2 className="h-4 w-4 text-up" aria-hidden />
                  <span>Configured — live mode available</span>
                </>
              ) : (
                <>
                  <XCircle className="h-4 w-4 text-down" aria-hidden />
                  <span>Missing — simulation mode only</span>
                </>
              )}
            </div>
            <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
              Then run <span className="font-mono">python3 -m app.main dashboard</span> (without{' '}
              <span className="font-mono">--simulate</span>) to trade on the live NSE feed. History
              import happens automatically at startup.
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Database Storage Monitoring & Retention */}
      <Card className="border-border bg-card">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Database className="h-4 w-4 text-primary" aria-hidden />
                Database Storage &amp; Retention Monitoring
              </CardTitle>
              <CardDescription className="mt-1">
                Monitors SQLite database and WAL storage. Automatically purges raw market ticks older than 7 days daily.
              </CardDescription>
            </div>
            <Button
              size="sm"
              variant="outline"
              disabled={cleaning}
              onClick={handleCleanup}
              className="min-h-9"
            >
              {cleaning ? (
                <>
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                  Cleaning…
                </>
              ) : (
                <>
                  <Trash2 className="mr-1.5 h-3.5 w-3.5 text-muted-foreground" />
                  Run 7-Day Cleanup
                </>
              )}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {cleanupMessage && (
            <div className="rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-xs font-medium text-primary">
              {cleanupMessage}
            </div>
          )}

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">DB File Size</span>
              <p className="mt-1 font-mono text-lg font-semibold tabular">
                {stats?.db_size_mb !== undefined ? `${stats.db_size_mb} MB` : '—'}
              </p>
            </div>
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">WAL Size</span>
              <p className="mt-1 font-mono text-lg font-semibold tabular">
                {stats?.wal_size_mb !== undefined ? `${stats.wal_size_mb} MB` : '0.00 MB'}
              </p>
            </div>
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">Raw Market Ticks</span>
              <p className="mt-1 font-mono text-lg font-semibold tabular">
                {stats?.raw_market_tick_count !== undefined
                  ? stats.raw_market_tick_count.toLocaleString('en-IN')
                  : '—'}
              </p>
            </div>
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">Completed Candles</span>
              <p className="mt-1 font-mono text-lg font-semibold tabular">
                {stats?.candle_count !== undefined ? stats.candle_count.toLocaleString('en-IN') : '—'}
              </p>
            </div>
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">Live Candles</span>
              <p className="mt-1 font-mono text-lg font-semibold text-emerald-600 dark:text-emerald-400 tabular">
                {stats?.live_candle_count !== undefined
                  ? stats.live_candle_count.toLocaleString('en-IN')
                  : '—'}
              </p>
            </div>
            <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
              <span className="text-[11px] font-medium text-muted-foreground">Historical Candles</span>
              <p className="mt-1 font-mono text-lg font-semibold text-muted-foreground tabular">
                {stats?.historical_candle_count !== undefined
                  ? stats.historical_candle_count.toLocaleString('en-IN')
                  : '—'}
              </p>
            </div>
          </div>

          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <div className="rounded-md border border-border/50 bg-muted/10 p-3 space-y-1">
              <div className="flex items-center gap-2 font-medium text-foreground">
                <HardDrive className="h-3.5 w-3.5 text-primary" />
                <span>Tick Timestamp Range</span>
              </div>
              <p className="font-mono text-muted-foreground text-[11px]">
                Oldest: {stats?.oldest_tick_timestamp ?? 'None'}<br />
                Newest: {stats?.newest_tick_timestamp ?? 'None'}
              </p>
            </div>

            <div className="rounded-md border border-border/50 bg-muted/10 p-3 space-y-1">
              <div className="flex items-center gap-2 font-medium text-foreground">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                <span>Last Retention Cleanup</span>
              </div>
              {stats?.last_cleanup ? (
                <p className="font-mono text-muted-foreground text-[11px]">
                  {stats.last_cleanup.timestamp?.slice(0, 19).replace('T', ' ')} UTC ·{' '}
                  {stats.last_cleanup.deleted_rows.toLocaleString('en-IN')} deleted in{' '}
                  {stats.last_cleanup.duration_seconds}s
                </p>
              ) : (
                <p className="text-muted-foreground text-[11px]">Scheduled once daily (every 24 hours)</p>
              )}
            </div>
          </div>

          <div className="rounded-md bg-secondary/40 p-3 text-xs text-muted-foreground space-y-1">
            <p className="font-medium text-foreground">Data Preservation Policy</p>
            <p>
              Paper trades ({stats?.paper_trade_count ?? 0}), open positions ({stats?.open_position_count ?? 0}),
              completed candles ({stats?.candle_count ?? 0}), paper accounts, and candidate universes are permanently preserved
              and never deleted by retention cleanup.
            </p>
          </div>
        </CardContent>
      </Card>

      <Card className="border-border bg-card">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <ShieldAlert className="h-4 w-4 text-primary" aria-hidden />
            Safety rails
          </CardTitle>
          <CardDescription>Enforced by the engine on every evaluation cycle.</CardDescription>
        </CardHeader>
        <CardContent>
          <ul className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
            <li className="flex gap-2">
              <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-primary" aria-hidden />
              Duplicate-candle protection — each candle is claimed exactly once (database-enforced).
            </li>
            <li className="flex gap-2">
              <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-primary" aria-hidden />
              Stale-data check — candles older than {data?.risk.max_candle_age_minutes ?? 10} minutes
              are never traded on.
            </li>
            <li className="flex gap-2">
              <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-primary" aria-hidden />
              Per-stock position limit (value and % of cash), editable per symbol on the Watchlist.
            </li>
            <li className="flex gap-2">
              <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-primary" aria-hidden />
              Global cap of {data?.risk.global_max_open_positions ?? 5} open positions across all
              stocks.
            </li>
          </ul>
        </CardContent>
      </Card>

      <Card className="border-border bg-card">
        <CardHeader>
          <CardTitle className="text-base">CLI reference</CardTitle>
          <CardDescription>Every operation is also available from the terminal.</CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="space-y-2.5">
            {CLI_COMMANDS.map(([cmd, desc]) => (
              <div key={cmd} className="flex flex-col gap-0.5 sm:flex-row sm:items-baseline sm:gap-3">
                <dt className="shrink-0 font-mono text-xs text-primary">$ {cmd}</dt>
                <dd className="text-xs text-muted-foreground">{desc}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
    </div>
  )
}
