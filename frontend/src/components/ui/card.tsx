import type { ReactNode } from 'react'
import { AlertCircle, CheckCircle2, Info, AlertTriangle } from 'lucide-react'
import { cn } from '@/lib/utils'

export function PageHeader({
  title,
  subtitle,
  actions,
  badge,
}: {
  title: string
  subtitle?: ReactNode
  actions?: ReactNode
  badge?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4 pb-2 border-b border-border/70">
      <div className="space-y-1 min-w-0">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="font-display text-2xl font-bold tracking-tight text-navy-950 dark:text-white">{title}</h1>
          {badge}
        </div>
        {subtitle && <p className="text-sm text-muted">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

export function SectionCard({
  title,
  subtitle,
  actions,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode
  subtitle?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
}) {
  return (
    <section
      className={cn(
        'rounded-xl border border-border bg-surface shadow-2xs overflow-hidden',
        className,
      )}
    >
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border/80 px-5 py-3.5 bg-slate-50/50 dark:bg-slate-900/30">
          <div className="min-w-0">
            {title && <h2 className="font-display text-sm font-semibold text-navy-950 dark:text-white">{title}</h2>}
            {subtitle && <p className="text-xs text-muted mt-0.5">{subtitle}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={cn('p-5', bodyClassName)}>{children}</div>
    </section>
  )
}

export function KpiCard({
  label,
  value,
  hint,
  icon,
  tone = 'default',
  onClick,
  active,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  icon?: ReactNode
  tone?: 'default' | 'accent' | 'pass' | 'fail' | 'blocked'
  onClick?: () => void
  active?: boolean
}) {
  const toneRing: Record<string, string> = {
    default: 'border-border hover:border-accent/50',
    accent: 'border-blue-200 dark:border-blue-900/60 hover:border-accent',
    pass: 'border-emerald-200 dark:border-emerald-900/60 hover:border-emerald-500',
    fail: 'border-red-200 dark:border-red-900/60 hover:border-red-500',
    blocked: 'border-amber-200 dark:border-amber-900/60 hover:border-amber-500',
  }
  const valueTone: Record<string, string> = {
    default: 'text-navy-950 dark:text-white',
    accent: 'text-accent',
    pass: 'text-pass dark:text-emerald-400',
    fail: 'text-fail dark:text-red-400',
    blocked: 'text-blocked dark:text-amber-400',
  }
  const Tag = onClick ? 'button' : 'div'
  return (
    <Tag
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      className={cn(
        'text-left rounded-xl border bg-surface p-4 shadow-2xs transition-colors flex flex-col justify-between gap-2 w-full',
        toneRing[tone],
        onClick && 'cursor-pointer hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
        active && 'ring-2 ring-accent/40 border-accent',
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-muted">{label}</span>
        {icon && <span className="text-muted/80">{icon}</span>}
      </div>
      <div className={cn('font-display text-2xl font-bold tabular-nums leading-none', valueTone[tone])}>
        {value}
      </div>
      {hint && <div className="text-[11px] text-muted leading-snug">{hint}</div>}
    </Tag>
  )
}

export function AlertBanner({
  tone = 'info',
  title,
  message,
  action,
}: {
  tone?: 'info' | 'success' | 'warning' | 'error'
  title?: string
  message: ReactNode
  action?: ReactNode
}) {
  const styles = {
    info: 'border-blue-200 bg-blue-50/80 text-blue-950 dark:border-blue-900/70 dark:bg-blue-950/30 dark:text-blue-100',
    success:
      'border-emerald-200 bg-emerald-50/80 text-emerald-950 dark:border-emerald-900/70 dark:bg-emerald-950/30 dark:text-emerald-100',
    warning:
      'border-amber-200 bg-amber-50/80 text-amber-950 dark:border-amber-900/70 dark:bg-amber-950/30 dark:text-amber-100',
    error: 'border-red-200 bg-red-50/80 text-red-950 dark:border-red-900/70 dark:bg-red-950/30 dark:text-red-100',
  }
  const Icon =
    tone === 'error' ? AlertCircle : tone === 'warning' ? AlertTriangle : tone === 'success' ? CheckCircle2 : Info
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      className={cn('rounded-xl border px-4 py-3 text-sm flex flex-wrap items-center justify-between gap-3', styles[tone])}
    >
      <div className="flex items-start gap-2.5 min-w-0">
        <Icon className="h-4 w-4 shrink-0 mt-0.5" />
        <div className="min-w-0">
          {title && <div className="font-semibold text-xs uppercase tracking-wide mb-0.5">{title}</div>}
          <div className="text-sm leading-snug break-words">{message}</div>
        </div>
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}

export function ProgressBar({
  pct,
  tone = 'accent',
  label,
}: {
  pct: number
  tone?: 'accent' | 'pass' | 'blocked' | 'fail'
  label?: string
}) {
  const clamped = Math.min(100, Math.max(0, Number.isFinite(pct) ? pct : 0))
  const barColor =
    tone === 'pass' ? 'bg-pass' : tone === 'blocked' ? 'bg-blocked' : tone === 'fail' ? 'bg-fail' : 'bg-accent'
  return (
    <div className="space-y-1">
      {label && (
        <div className="flex justify-between text-[11px] text-muted">
          <span>{label}</span>
          <span className="tabular-nums font-medium">{clamped.toFixed(0)}%</span>
        </div>
      )}
      <div className="h-2 w-full rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
        <div className={cn('h-full rounded-full transition-all duration-300', barColor)} style={{ width: `${clamped}%` }} />
      </div>
    </div>
  )
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon?: ReactNode
  title: string
  description?: string
  action?: ReactNode
}) {
  return (
    <div className="rounded-xl border border-dashed border-border bg-slate-50/50 dark:bg-slate-900/20 px-6 py-10 text-center space-y-2.5">
      {icon && <div className="mx-auto w-fit text-muted">{icon}</div>}
      <div className="font-display font-semibold text-sm text-navy-950 dark:text-white">{title}</div>
      {description && <p className="text-xs text-muted max-w-md mx-auto">{description}</p>}
      {action && <div className="pt-2">{action}</div>}
    </div>
  )
}

export function LoadingSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="space-y-3 animate-pulse" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="h-12 rounded-xl bg-slate-200/70 dark:bg-slate-800/60" />
      ))}
    </div>
  )
}
