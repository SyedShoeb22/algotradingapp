import { useState } from 'react'
import { Card } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { SignalPill } from '@/components/StatusPill'
import { formatINR, formatPnl, formatTime, pnlClass } from '@/lib/format'
import type { CandidateItem, CandidateUniverseResponse } from '@/lib/types'
import { usePolling } from '@/hooks/usePolling'
import { fetchCandidates } from '@/lib/api'
import { useNavigate } from 'react-router'
import { Zap, Search, Radio, CheckCircle } from 'lucide-react'

export function CandidateUniverseTable() {
  const navigate = useNavigate()
  const candidateData = usePolling<CandidateUniverseResponse>(() => fetchCandidates(), 4000)
  const [filterText, setFilterText] = useState('')

  const response = candidateData.data
  const candidates: CandidateItem[] = response?.candidates ?? []

  const filteredCandidates = candidates.filter((c) => {
    if (!filterText.trim()) return true
    const q = filterText.toLowerCase()
    return (
      c.symbol.toLowerCase().includes(q) ||
      c.name.toLowerCase().includes(q) ||
      c.token.includes(q)
    )
  })

  const liveCount = candidates.filter((c) => c.live_subscription === 'LIVE_CONNECTED' || c.live_subscription === 'Connected').length
  const staleCount = candidates.filter((c) => c.live_subscription === 'STALE').length

  return (
    <Card className="border-border bg-card p-5 shadow-sm">
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-semibold tracking-tight text-foreground">
                Approved Candidate Universe
              </h2>
              <span className="rounded-md bg-secondary px-2 py-0.5 text-xs font-semibold tabular">
                {candidates.length} Stocks
              </span>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              Complete candidate stocks eligible for genuine LIVE WebSocket data and automatic PAPER trading execution.
            </p>
          </div>

          <div className="flex items-center gap-2">
            {liveCount > 0 ? (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-600 dark:text-emerald-400">
                <Radio className="h-3 w-3 animate-pulse" />
                {liveCount} / {candidates.length} Streaming Live
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-500/10 px-2.5 py-1 text-xs font-medium text-amber-600 dark:text-amber-400">
                <span className="h-2 w-2 rounded-full bg-amber-500" />
                {staleCount} / {candidates.length} Subscribed (Market Closed)
              </span>
            )}
            <div className="relative w-48 sm:w-64">
              <Search className="absolute left-2.5 top-2.5 h-3.5 w-3.5 text-muted-foreground" />
              <Input
                type="text"
                placeholder="Filter by symbol or name…"
                value={filterText}
                onChange={(e) => setFilterText(e.target.value)}
                className="h-8 pl-8 text-xs"
              />
            </div>
          </div>
        </div>

        {candidateData.error ? (
          <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-xs text-destructive">
            Failed to load candidate universe: {candidateData.error}
          </div>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-border">
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-[180px] text-xs font-semibold">Stock</TableHead>
                  <TableHead className="w-[110px] text-xs font-semibold">LIVE Feed</TableHead>
                  <TableHead className="text-right text-xs font-semibold">LTP (Live)</TableHead>
                  <TableHead className="text-xs font-semibold">Last Tick</TableHead>
                  <TableHead className="text-xs font-semibold">Candle Status</TableHead>
                  <TableHead className="text-center text-xs font-semibold">Strategy Signal</TableHead>
                  <TableHead className="text-center text-xs font-semibold">Paper Eligibility</TableHead>
                  <TableHead className="text-xs font-semibold">Paper Position</TableHead>
                  <TableHead className="text-right text-xs font-semibold">Paper P&L (Gross)</TableHead>
                  <TableHead className="text-xs font-semibold">Last Evaluation</TableHead>
                  <TableHead className="w-[80px] text-right text-xs font-semibold">Action</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredCandidates.map((c) => {
                  const hasPos = c.has_position && c.paper_position
                  const grossPnl = c.paper_pnl.gross_total

                  return (
                    <TableRow key={c.symbol} className="hover:bg-muted/30">
                      {/* 1. Stock */}
                      <TableCell className="font-medium">
                        <div className="flex items-center gap-1.5">
                          <div>
                            <div className="flex items-center gap-1">
                              <span className="font-mono text-xs font-bold text-foreground">
                                {c.symbol}
                              </span>
                              <span className="rounded bg-secondary px-1 text-[10px] font-mono text-muted-foreground">
                                {c.series}
                              </span>
                            </div>
                            <span className="text-[11px] text-muted-foreground line-clamp-1">
                              {c.name} · Token {c.token}
                            </span>
                          </div>
                        </div>
                      </TableCell>

                      {/* 2. LIVE subscription */}
                      <TableCell>
                        {(() => {
                          const isLive = c.live_subscription === 'LIVE_CONNECTED' || c.live_subscription === 'Connected'
                          const isStale = c.live_subscription === 'STALE'
                          let badgeBg = 'bg-destructive/15 text-destructive'
                          let dotBg = 'bg-destructive'
                          let label: string = c.live_subscription

                          if (isLive) {
                            badgeBg = 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                            dotBg = 'bg-emerald-500 animate-pulse'
                            label = 'Connected'
                          } else if (isStale) {
                            badgeBg = 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                            dotBg = 'bg-amber-500'
                            label = 'Stale'
                          } else {
                            badgeBg = 'bg-destructive/15 text-destructive'
                            dotBg = 'bg-destructive'
                            label = 'Disconnected'
                          }

                          return (
                            <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${badgeBg}`}>
                              <span className={`h-1.5 w-1.5 rounded-full ${dotBg}`} />
                              {label}
                            </span>
                          )
                        })()}
                      </TableCell>

                      {/* 3. LTP */}
                      <TableCell className="text-right font-mono text-xs font-semibold tabular">
                        {c.ltp !== null ? formatINR(c.ltp) : <span className="text-muted-foreground">—</span>}
                      </TableCell>

                      {/* 4. Last tick */}
                      <TableCell className="text-xs text-muted-foreground">
                        {c.last_tick_at ? (
                          <span className="font-mono tabular">
                            {formatTime(c.last_tick_at)}
                          </span>
                        ) : (
                          <span className="text-muted-foreground">Awaiting ticks</span>
                        )}
                      </TableCell>

                      {/* 5. Candle status */}
                      <TableCell className="text-xs">
                        {c.candle_status.start ? (
                          <div className="space-y-0.5">
                            <span className="font-mono text-[11px] tabular text-foreground">
                              {c.candle_status.age_minutes !== null ? `${c.candle_status.age_minutes}m ago` : 'Fresh'}
                            </span>
                            <span className="block text-[10px] text-muted-foreground">
                              {c.candle_status.tick_count} ticks · {c.candle_status.source ?? 'live'}
                            </span>
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted-foreground">Building candles…</span>
                        )}
                      </TableCell>

                      {/* 6. Strategy signal */}
                      <TableCell className="text-center">
                        <SignalPill signal={c.strategy_signal} />
                      </TableCell>

                      {/* 7. Paper eligibility */}
                      <TableCell className="text-center">
                        <span className="inline-flex items-center gap-1 rounded bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-600 dark:text-emerald-400">
                          <CheckCircle className="h-3 w-3" />
                          {c.paper_eligibility}
                        </span>
                      </TableCell>

                      {/* 8. Paper position */}
                      <TableCell className="text-xs">
                        {hasPos ? (
                          <div>
                            <span className="font-mono font-semibold tabular text-foreground">
                              {c.paper_position!.quantity} qty @ {formatINR(c.paper_position!.average_price)}
                            </span>
                            <span className="block text-[10px] text-muted-foreground">
                              LTP: {formatINR(c.paper_position!.last_price)}
                            </span>
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted-foreground">No position (0 qty)</span>
                        )}
                      </TableCell>

                      {/* 9. Paper P&L */}
                      <TableCell className="text-right">
                        <div className="space-y-0.5">
                          <span className={pnlClass(grossPnl) + ' font-mono text-xs font-semibold tabular'}>
                            {formatPnl(grossPnl)}
                          </span>
                          <span className="block text-[9px] text-muted-foreground">
                            Gross before costs
                          </span>
                        </div>
                      </TableCell>

                      {/* 10. Last evaluation */}
                      <TableCell className="text-xs text-muted-foreground">
                        {c.last_evaluation.timestamp ? (
                          <div>
                            <span className="font-mono text-[11px] tabular">
                              {formatTime(c.last_evaluation.timestamp)}
                            </span>
                            <span className="block text-[10px] text-muted-foreground">
                              {c.last_evaluation.status}
                            </span>
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted-foreground">Ready</span>
                        )}
                      </TableCell>

                      {/* Action */}
                      <TableCell className="text-right">
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => navigate(`/trading?symbol=${encodeURIComponent(c.symbol)}`)}
                          className="h-7 text-xs font-medium px-2"
                        >
                          <Zap className="mr-1 h-3 w-3 text-amber-500" />
                          Trade
                        </Button>
                      </TableCell>
                    </TableRow>
                  )
                })}

                {filteredCandidates.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={11} className="py-8 text-center text-xs text-muted-foreground">
                      No candidate stocks match your search filter.
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </div>
        )}
      </div>
    </Card>
  )
}
