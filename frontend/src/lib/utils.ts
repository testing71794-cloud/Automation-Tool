import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function statusColor(status?: string | null) {
  switch ((status || '').toLowerCase()) {
    case 'passed':
      return 'text-pass'
    case 'failed':
      return 'text-fail'
    case 'blocked':
      return 'text-blocked'
    case 'skipped':
    case 'error':
      return 'text-skipped'
    default:
      return 'text-muted'
  }
}

export function statusBadge(status?: string | null) {
  switch ((status || '').toLowerCase()) {
    case 'passed':
    case 'ready for execution':
    case 'runtime verified':
      return 'bg-emerald-50 text-pass border-emerald-200 dark:bg-emerald-950/40 dark:border-emerald-800'
    case 'failed':
      return 'bg-red-50 text-fail border-red-200 dark:bg-red-950/40 dark:border-red-800'
    case 'blocked':
    case 'pending developer id implementation':
      return 'bg-amber-50 text-blocked border-amber-200 dark:bg-amber-950/40 dark:border-amber-800'
    case 'no automated ui coverage':
      return 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800/70 dark:text-slate-300 dark:border-slate-600'
    case 'design ready / pending runtime validation':
    case 'running':
    case 'queued':
      return 'bg-blue-50 text-accent border-blue-200 dark:bg-blue-950/40 dark:border-blue-800'
    default:
      return 'bg-slate-50 text-skipped border-slate-200 dark:bg-slate-900 dark:border-slate-700'
  }
}
