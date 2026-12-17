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
    case 'error':
    case 'error_infra':
      return 'text-rose-700 dark:text-rose-300'
    case 'blocked':
      return 'text-blocked'
    case 'not_executed':
      return 'text-slate-600 dark:text-slate-300'
    case 'skipped':
    case 'cancelled':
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
    case 'ready':
      return 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800'
    case 'failed':
      return 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-800'
    case 'error':
    case 'error_infra':
    case 'infra error':
    case 'appium unavailable':
    case 'device disconnected':
    case 'recovery failed':
    case 'session initialization failed':
      return 'bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-950/50 dark:text-rose-200 dark:border-rose-800'
    case 'blocked':
    case 'pending developer id implementation':
    case 'unauthorized':
    case 'screen locked':
    case 'application missing':
      return 'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800'
    case 'no automated ui coverage':
    case 'not_executed':
      return 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800/70 dark:text-slate-300 dark:border-slate-600'
    case 'design ready / pending runtime validation':
    case 'running':
    case 'queued':
    case 'checking':
    case 'executing':
    case 'recovering':
      return 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-800'
    default:
      return 'bg-slate-50 text-slate-600 border-slate-200 dark:bg-slate-900 dark:text-slate-300 dark:border-slate-700'
  }
}
