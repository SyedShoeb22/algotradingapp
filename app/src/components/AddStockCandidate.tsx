import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { addCandidate } from '@/lib/api'
import { CheckCircle2, AlertCircle, Loader2, Plus, ShieldCheck } from 'lucide-react'

interface AddStockCandidateProps {
  onCandidateAdded?: () => void
}

export function AddStockCandidate({ onCandidateAdded }: AddStockCandidateProps) {
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [addedCandidate, setAddedCandidate] = useState<any | null>(null)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = query.trim()
    if (!trimmed) {
      setError('Please enter an NSE stock name or symbol (e.g. TCS, Tata Consultancy Services, INFY).')
      return
    }

    setLoading(true)
    setError(null)
    setSuccess(null)
    setAddedCandidate(null)

    try {
      const response = await addCandidate(trimmed)
      setSuccess(response.message)
      setAddedCandidate(response.candidate)
      setQuery('')
      if (onCandidateAdded) {
        onCandidateAdded()
      }
    } catch (err: any) {
      setError(err?.message || 'Failed to resolve and add candidate.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Card className="border-border bg-card p-5 shadow-sm">
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-semibold tracking-tight text-foreground">
                Add Stock Candidate
              </h2>
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-600 dark:text-emerald-400">
                <ShieldCheck className="h-3 w-3" />
                Paper Execution Only
              </span>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              Enter an NSE stock name or symbol (e.g.{' '}
              <span className="font-mono font-medium text-foreground">TCS</span>,{' '}
              <span className="font-medium text-foreground">Tata Consultancy Services</span>,{' '}
              <span className="font-mono font-medium text-foreground">INFY</span>). The system resolves its official Angel One token, subscribes to genuine LIVE WebSocket market data, and automatically enables PAPER trading eligibility.
            </p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="flex flex-col gap-3 sm:flex-row sm:items-center">
          <div className="relative flex-1">
            <Input
              type="text"
              placeholder="Enter NSE stock name or symbol (e.g. TCS, Tata Consultancy Services, INFY, ARVEE)"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value)
                if (error) setError(null)
              }}
              disabled={loading}
              className="h-10 text-sm font-medium"
            />
          </div>
          <Button
            type="submit"
            disabled={loading || !query.trim()}
            className="h-10 min-w-36 gap-2"
          >
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                Resolving…
              </>
            ) : (
              <>
                <Plus className="h-4 w-4" />
                Add Candidate
              </>
            )}
          </Button>
        </form>

        {error && (
          <Alert variant="destructive" className="border-destructive/40 bg-destructive/10 text-xs">
            <AlertCircle className="h-4 w-4" />
            <AlertTitle className="text-xs font-semibold">Candidate Resolution Error</AlertTitle>
            <AlertDescription className="mt-1 text-xs leading-relaxed">
              {error}
            </AlertDescription>
          </Alert>
        )}

        {success && (
          <Alert className="border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 text-xs">
            <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
            <AlertTitle className="text-xs font-semibold">Stock Added Successfully</AlertTitle>
            <AlertDescription className="mt-1 text-xs leading-relaxed">
              {success}
              {addedCandidate && (
                <div className="mt-2 flex flex-wrap gap-2 text-[11px] font-mono">
                  <span className="rounded bg-emerald-500/20 px-2 py-0.5">
                    Symbol: {addedCandidate.symbol}
                  </span>
                  <span className="rounded bg-emerald-500/20 px-2 py-0.5">
                    Token: {addedCandidate.token}
                  </span>
                  <span className="rounded bg-emerald-500/20 px-2 py-0.5">
                    Series: {addedCandidate.series}
                  </span>
                  <span className="rounded bg-emerald-500/20 px-2 py-0.5">
                    Paper Eligibility: ENABLED
                  </span>
                </div>
              )}
            </AlertDescription>
          </Alert>
        )}
      </div>
    </Card>
  )
}
