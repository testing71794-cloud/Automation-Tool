import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { ProgressBar } from '@/components/ui/card'

export function GenerationProgressBanner({
  active,
  label,
  detail,
  pctOverride,
}: {
  active: boolean
  label: string
  detail?: string
  pctOverride?: number
}) {
  const [pct, setPct] = useState(0)
  const [elapsedSec, setElapsedSec] = useState(0)

  useEffect(() => {
    if (!active) {
      setPct(0)
      setElapsedSec(0)
      return
    }
    setPct((prev) => (prev > 8 ? prev : 8))
    const startedAt = Date.now()
    const timer = window.setInterval(() => {
      const sec = Math.floor((Date.now() - startedAt) / 1000)
      setElapsedSec(sec)
      setPct((prev) => {
        if (prev >= 92) return prev
        const remaining = 92 - prev
        const step = Math.max(0.6, remaining * 0.08)
        return Math.min(92, prev + step)
      })
    }, 250)
    return () => window.clearInterval(timer)
  }, [active])

  if (!active) return null

  const displayPct = pctOverride !== undefined ? pctOverride : pct

  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-xl border border-accent/30 bg-accent/5 px-4 py-3 space-y-2"
    >
      <div className="flex items-center justify-between gap-3 text-xs">
        <div className="flex items-center gap-2 font-medium text-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin text-accent shrink-0" />
          <span>{label}</span>
        </div>
        <span className="tabular-nums text-[11px] text-muted shrink-0">
          {elapsedSec}s elapsed
        </span>
      </div>
      <ProgressBar pct={displayPct} tone="accent" label={detail || 'Processing…'} />
    </div>
  )
}
