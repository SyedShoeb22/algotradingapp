import { getApiHealth } from '@/lib/api'
import { useEffect, useState } from 'react'

/** Shows a warning badge if the dashboard backend API is disconnected. */
export function ConnectionBanner() {
  const [health, setHealth] = useState(getApiHealth())

  useEffect(() => {
    const check = () => setHealth(getApiHealth())
    check()
    const id = window.setInterval(check, 2000)
    return () => window.clearInterval(id)
  }, [])

  if (health.connected) return null

  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-destructive/40 bg-destructive/10 px-3 py-1 text-[11px] font-medium text-destructive">
      <span className="h-1.5 w-1.5 rounded-full bg-destructive animate-pulse" aria-hidden />
      Backend API disconnected {health.error ? `(${health.error})` : ''}
    </span>
  )
}
