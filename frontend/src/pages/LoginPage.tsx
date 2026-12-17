import { useState, type FormEvent } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import {
  Eye,
  EyeOff,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Workflow,
  FileCheck2,
  WifiOff,
  CheckCircle2,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AlertBanner } from '@/components/ui/card'
import { useAuth } from '@/lib/auth'

export function LoginPage() {
  const { session, loading, login, backendOffline, error: authError, refresh } = useAuth()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [retrying, setRetrying] = useState(false)

  if (!loading && session) {
    const from = (location.state as { from?: string } | null)?.from ?? '/'
    return <Navigate to={from} replace />
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      await login(email.trim(), password)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
    } finally {
      setSubmitting(false)
    }
  }

  const onRetryConnection = async () => {
    setRetrying(true)
    setError(null)
    try {
      await refresh()
    } finally {
      setRetrying(false)
    }
  }

  return (
    <div className="min-h-screen grid lg:grid-cols-12 bg-[#f8fafc] dark:bg-[#0b1220]">
      {/* Left Enterprise Brand Panel */}
      <div className="hidden lg:flex lg:col-span-6 xl:col-span-7 flex-col justify-between p-12 bg-[#0b132b] text-white relative overflow-hidden">
        <div
          className="pointer-events-none absolute inset-0 opacity-25"
          style={{
            backgroundImage:
              'radial-gradient(circle at 18% 22%, #2d5bff 0%, transparent 42%), radial-gradient(circle at 82% 78%, #10b981 0%, transparent 40%)',
          }}
        />
        <div className="relative z-10 flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-[10px] bg-accent font-display text-base font-bold text-white shadow-[0_4px_14px_rgba(45,91,255,0.4)]">
            MA
          </div>
          <div>
            <div className="font-display text-lg font-bold tracking-tight">Mobile Automation Portal</div>
            <div className="text-xs text-slate-300">Enterprise QA Control Plane · Local-First</div>
          </div>
        </div>

        <div className="relative z-10 space-y-6 max-w-xl">
          <h1 className="font-display text-3xl xl:text-4xl font-bold leading-tight tracking-tight">
            From Figma design flows to verified Appium Python execution.
          </h1>
          <p className="text-sm text-slate-300 leading-relaxed">
            Manage 8+ mobile applications with strict project isolation, deterministic locator verification,
            approval-gated pipelines, and traceable physical-device reports.
          </p>
          <div className="grid sm:grid-cols-2 gap-3 pt-2">
            {[
              {
                icon: Workflow,
                title: '8-Stage Guided Pipeline',
                desc: 'Resumable orchestration from Figma extraction through HTML & Excel reports.',
              },
              {
                icon: ShieldCheck,
                title: 'Honest Locator Evidence',
                desc: 'Separates Figma-extracted, mapped, and runtime-verified mobile locators.',
              },
              {
                icon: Smartphone,
                title: 'Physical Device Execution',
                desc: 'Appium Python scripts with ADB/iOS preflight, locking, and live artifacts.',
              },
              {
                icon: FileCheck2,
                title: 'Multi-Project Isolation',
                desc: 'Dedicated screens, suites, scripts, runs, and role permissions per project.',
              },
            ].map((item) => {
              const Icon = item.icon
              return (
                <div
                  key={item.title}
                  className="rounded-[12px] border border-white/10 bg-white/[0.05] p-4 backdrop-blur-xs space-y-1.5"
                >
                  <div className="flex items-center gap-2 text-sm font-semibold text-white">
                    <Icon className="h-4 w-4 text-[#7a95ff] shrink-0" />
                    <span>{item.title}</span>
                  </div>
                  <p className="text-xs text-slate-300 leading-relaxed">{item.desc}</p>
                </div>
              )
            })}
          </div>
        </div>

        <div className="relative z-10 flex items-center justify-between text-xs text-slate-400 border-t border-white/10 pt-5">
          <span>FastAPI · SQLite (PostgreSQL-ready) · Appium Python</span>
          <span>Standalone Local Portal</span>
        </div>
      </div>

      {/* Right Sign-in Panel */}
      <div className="lg:col-span-6 xl:col-span-5 flex flex-col justify-center items-center p-6 sm:p-10">
        <div className="w-full max-w-md space-y-6">
          {/* Mobile/compact brand header */}
          <div className="flex items-center gap-3 lg:hidden">
            <div className="grid h-9 w-9 place-items-center rounded-xl bg-navy-900 font-display text-sm font-bold text-white">
              MA
            </div>
            <div>
              <div className="font-display text-base font-bold text-navy-950 dark:text-white">
                Mobile Automation Portal
              </div>
              <div className="text-xs text-muted">Enterprise QA Control Plane</div>
            </div>
          </div>

          <div className="rounded-[16px] border border-border bg-surface p-7 sm:p-8 shadow-[var(--shadow-card)] space-y-6">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-display text-2xl font-bold tracking-tight text-navy-950 dark:text-white">
                  Sign in
                </h2>
                <p className="text-sm text-muted mt-1">
                  Enter your workspace credentials to access the portal.
                </p>
              </div>
              <div
                className={
                  backendOffline
                    ? 'inline-flex items-center gap-1.5 rounded-full border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-medium text-red-700 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300'
                    : 'inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300'
                }
                title={backendOffline ? 'FastAPI backend unreachable on :8000' : 'FastAPI backend API connected'}
              >
                {backendOffline ? (
                  <>
                    <WifiOff className="h-3 w-3" />
                    API Offline
                  </>
                ) : (
                  <>
                    <CheckCircle2 className="h-3 w-3" />
                    API Ready
                  </>
                )}
              </div>
            </div>

            {backendOffline && (
              <AlertBanner
                tone="error"
                title="Backend API Unavailable"
                message={
                  authError ||
                  'Cannot reach the FastAPI backend on http://127.0.0.1:8000. Start or restart the portal using Start_Portal.sh (macOS) or Start_Portal.bat (Windows).'
                }
                action={
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={onRetryConnection}
                    disabled={retrying}
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${retrying ? 'animate-spin' : ''}`} />
                    Retry
                  </Button>
                }
              />
            )}

            <form onSubmit={onSubmit} className="space-y-4">
              <div className="space-y-1.5">
                <label htmlFor="login-email" className="block text-xs font-semibold uppercase tracking-wide text-muted">
                  Email address
                </label>
                <Input
                  id="login-email"
                  type="email"
                  placeholder="qa.engineer@company.local"
                  autoComplete="username"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                  disabled={submitting}
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="login-password"
                  className="block text-xs font-semibold uppercase tracking-wide text-muted"
                >
                  Password
                </label>
                <div className="relative">
                  <Input
                    id="login-password"
                    type={showPassword ? 'text' : 'password'}
                    placeholder="Enter your password"
                    autoComplete="current-password"
                    className="pr-10"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    disabled={submitting}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded-md p-1 text-muted hover:text-navy-950 dark:hover:text-white transition"
                    tabIndex={0}
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </div>

              {error && (
                <AlertBanner
                  tone="error"
                  title="Sign-in Failed"
                  message={error}
                />
              )}

              <Button type="submit" size="lg" className="w-full" disabled={submitting}>
                {submitting ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Signing in…
                  </>
                ) : (
                  'Sign in to Portal'
                )}
              </Button>
            </form>

            <div className="border-t border-border pt-4 text-xs text-muted flex items-center justify-between gap-2">
              <span>Session secured with HttpOnly cookies</span>
              <span className="font-mono text-[11px]">:8000 ↔ :5173</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
