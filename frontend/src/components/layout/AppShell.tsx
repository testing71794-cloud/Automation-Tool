import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import {
  LayoutDashboard,
  FileSpreadsheet,
  Crosshair,
  Code2,
  PlayCircle,
  BarChart3,
  FolderOpen,
  FolderKanban,
  HelpCircle,
  Moon,
  Sun,
  PanelLeftClose,
  PanelLeftOpen,
  Workflow,
  Settings,
  GitBranch,
  BookOpen,
  LogOut,
  Smartphone,
  Menu,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { useProject } from '@/lib/project'
import { useAuth } from '@/lib/auth'

type NavSection = {
  label: string
  items: Array<{ to: string; label: string; icon: typeof LayoutDashboard }>
}

const navSections: NavSection[] = [
  {
    label: 'Overview',
    items: [
      { to: '/', label: 'Dashboard', icon: LayoutDashboard },
      { to: '/projects', label: 'Projects', icon: FolderKanban },
      { to: '/workflow', label: 'Automation Workflow', icon: GitBranch },
    ],
  },
  {
    label: 'Design & Suite',
    items: [
      { to: '/figma-flow', label: 'Figma & Flow', icon: Workflow },
      { to: '/clarifications', label: 'QA Clarifications', icon: HelpCircle },
      { to: '/test-cases', label: 'Test Cases', icon: FileSpreadsheet },
      { to: '/locators', label: 'Locators', icon: Crosshair },
    ],
  },
  {
    label: 'Automation & Quality',
    items: [
      { to: '/scripts', label: 'Scripts', icon: Code2 },
      { to: '/execution', label: 'Automation Execution', icon: PlayCircle },
      { to: '/reports', label: 'Reports', icon: BarChart3 },
    ],
  },
  {
    label: 'Administration',
    items: [
      { to: '/settings', label: 'Settings & Admin', icon: Settings },
      { to: '/settings/knowledge', label: 'Knowledge Base', icon: BookOpen },
    ],
  },
]

const NEW_PROJECT = '__new__'

export function AppShell() {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('map-sidebar') === 'collapsed')
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const [dark, setDark] = useState(() => localStorage.getItem('map-theme') === 'dark')
  const { project, projects, error, switchProject, createProject } = useProject()
  const { session, logout } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const prevProjectIdRef = useRef<number | undefined>(undefined)
  const [projectError, setProjectError] = useState<string | null>(null)

  useEffect(() => {
    if (
      project?.id != null &&
      prevProjectIdRef.current !== undefined &&
      prevProjectIdRef.current !== project.id &&
      location.search
    ) {
      navigate(location.pathname, { replace: true })
    }
    if (project?.id != null) {
      prevProjectIdRef.current = project.id
    }
  }, [project?.id])

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    localStorage.setItem('map-theme', dark ? 'dark' : 'light')
  }, [dark])

  useEffect(() => {
    localStorage.setItem('map-sidebar', collapsed ? 'collapsed' : 'expanded')
  }, [collapsed])

  const onProjectChange = async (value: string) => {
    setProjectError(null)
    try {
      if (value === NEW_PROJECT) {
        const name = window.prompt('New project name')?.trim()
        if (name) {
          await createProject(name)
          if (location.search) navigate(location.pathname, { replace: true })
        }
        return
      }
      if (location.search) navigate(location.pathname, { replace: true })
      await switchProject(Number(value))
    } catch (e: unknown) {
      setProjectError(String((e as Error).message || e))
    }
  }

  const onSignOut = async () => {
    await logout().catch(() => undefined)
    navigate('/login', { replace: true })
  }

  const activeProjects = projects.filter((p) => !p.counts?.archived)
  const initials = (session?.user.display_name || session?.user.email || 'U').slice(0, 2).toUpperCase()

  return (
    <div className="h-dvh w-full overflow-hidden flex bg-[var(--color-bg)]">
      {mobileNavOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/50 md:hidden"
          onClick={() => setMobileNavOpen(false)}
          aria-hidden="true"
        />
      )}
      <aside
        id="primary-sidebar"
        aria-label="Primary navigation"
        className={cn(
          'fixed inset-y-0 left-0 md:relative md:inset-y-auto h-full border-r border-white/8 bg-[#0b132b] text-slate-100 transition-all duration-200 flex flex-col shrink-0 z-40 md:z-20',
          collapsed ? 'md:w-[76px]' : 'md:w-[268px]',
          mobileNavOpen ? 'translate-x-0 w-[268px]' : '-translate-x-full md:translate-x-0',
        )}
      >
        <div className="flex items-center gap-3 px-4 h-16 border-b border-white/10 shrink-0">
          <div className="h-9 w-9 rounded-[10px] bg-accent grid place-items-center text-white shadow-[0_4px_12px_rgba(45,91,255,0.35)] shrink-0">
            <Smartphone className="h-4.5 w-4.5" />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="font-display text-sm font-bold tracking-tight text-white truncate">
                Mobile Automation
              </div>
              <div className="text-[11px] text-slate-400">Enterprise QA Portal</div>
            </div>
          )}
        </div>

        <div className="px-3 py-3 border-b border-white/10 shrink-0">
          {collapsed ? (
            <Link
              to="/projects"
              title={project ? `Active project: ${project.name}` : 'Projects'}
              className="h-9 w-9 mx-auto rounded-[10px] bg-white/10 hover:bg-white/15 grid place-items-center text-slate-200"
            >
              <FolderOpen className="h-4 w-4" />
            </Link>
          ) : (
            <div className="rounded-[12px] bg-white/[0.05] border border-white/10 px-3 py-2.5 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
                <span className="flex items-center gap-1.5">
                  <FolderOpen className="h-3 w-3 text-[#7a95ff]" /> Workspace ({activeProjects.length})
                </span>
                <Link to="/projects" className="text-[#7a95ff] hover:text-white">
                  Manage
                </Link>
              </div>
              <div
                className="font-display text-sm font-semibold text-white leading-tight truncate"
                data-testid="active-project-name"
                title={project?.name}
              >
                {project?.name ?? 'Loading…'}
              </div>
              {project && (
                <select
                  aria-label="Switch project"
                  className="w-full h-8 rounded-[10px] border border-white/15 bg-[#101828] px-2 text-xs text-slate-100 focus:border-accent"
                  value={String(project.id)}
                  onChange={(e) => onProjectChange(e.target.value)}
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                      {p.counts?.archived ? ' [Archived]' : ''} ({p.counts.test_cases ?? 0} cases)
                    </option>
                  ))}
                  <option value={NEW_PROJECT}>+ Create new project…</option>
                </select>
              )}
              {projectError && <div className="text-[11px] text-red-300">{projectError}</div>}
            </div>
          )}
        </div>

        <nav className="flex-1 overflow-y-auto px-2.5 py-3 space-y-3">
          {navSections.map((section) => (
            <div key={section.label} className="space-y-0.5">
              {!collapsed && (
                <div className="px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                  {section.label}
                </div>
              )}
              {section.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.to === '/' || item.to === '/settings'}
                  title={collapsed ? item.label : undefined}
                  onClick={() => setMobileNavOpen(false)}
                  className={({ isActive }) =>
                    cn(
                      'flex items-center gap-2.5 rounded-[10px] px-2.5 py-2 text-[13px] font-medium transition-colors',
                      collapsed && 'justify-center px-0',
                      isActive
                        ? 'bg-accent text-white shadow-[0_4px_14px_rgba(45,91,255,0.35)]'
                        : 'text-slate-300 hover:bg-white/8 hover:text-white',
                    )
                  }
                >
                  <item.icon className="h-4 w-4 shrink-0" />
                  {!collapsed && <span className="truncate">{item.label}</span>}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>

        <div className="p-3 border-t border-white/10 shrink-0 space-y-2">
          {!collapsed && session && (
            <div className="rounded-[12px] border border-white/10 bg-white/[0.04] px-3 py-2.5 flex items-center gap-2.5">
              <div className="h-8 w-8 rounded-full bg-accent/25 text-white font-display font-bold text-[11px] grid place-items-center shrink-0">
                {initials}
              </div>
              <div className="min-w-0 leading-tight">
                <div className="text-xs font-semibold text-white truncate">{session.user.display_name}</div>
                <div className="text-[11px] text-slate-400 truncate">{session.role_label || 'User'}</div>
              </div>
            </div>
          )}
          <div className="flex items-center justify-between gap-1">
            <div className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="icon"
                className="h-8 w-8 text-slate-300 hover:text-white hover:bg-white/10"
                title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                onClick={() => setCollapsed((v) => !v)}
              >
                {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className="h-8 w-8 text-slate-300 hover:text-white hover:bg-white/10"
                title={dark ? 'Switch to light theme' : 'Switch to dark theme'}
                onClick={() => setDark((v) => !v)}
              >
                {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
              </Button>
            </div>
            {!collapsed && (
              <Button
                variant="ghost"
                size="sm"
                className="h-8 text-xs text-slate-300 hover:text-white hover:bg-white/10"
                onClick={onSignOut}
                title="Sign out"
              >
                <LogOut className="h-3.5 w-3.5" />
                <span>Sign out</span>
              </Button>
            )}
          </div>
        </div>
      </aside>

      <main className="flex-1 min-w-0 h-full overflow-y-auto flex flex-col">
        <header className="h-16 border-b border-border bg-surface/95 backdrop-blur sticky top-0 z-10 flex items-center justify-between gap-4 px-4 sm:px-6 shrink-0 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
          <div className="flex items-center gap-3 min-w-0">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="md:hidden h-8 w-8 shrink-0"
              aria-label={mobileNavOpen ? 'Close navigation menu' : 'Open navigation menu'}
              aria-expanded={mobileNavOpen}
              aria-controls="primary-sidebar"
              onClick={() => setMobileNavOpen((v) => !v)}
            >
              {mobileNavOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </Button>
            {project && (
              <Link
                to="/projects"
                title={`Active Project: ${project.name}`}
                className="flex min-w-0 max-w-full items-center gap-2 overflow-hidden whitespace-nowrap rounded-full border border-border bg-[#f9fafb] dark:bg-slate-900/60 px-3 py-1.5 text-xs hover:border-accent/50 transition-colors"
              >
                <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                <span className="text-muted shrink-0 hidden sm:inline">Active Project:</span>
                <span className="font-semibold text-navy-950 dark:text-white truncate">{project.name}</span>
              </Link>
            )}
            <span className="hidden xl:inline-block text-xs text-muted truncate shrink-0">
              Appium Python · Deterministic Figma-to-Execution QA Platform
            </span>
          </div>
          <div className="flex items-center gap-3 shrink-0">
            <Button variant="secondary" size="sm" asChild className="hidden md:inline-flex">
              <Link to="/workflow">
                <GitBranch className="h-3.5 w-3.5" />
                Workflow
              </Link>
            </Button>
            {session && (
              <div className="flex items-center gap-2.5 pl-2 border-l border-border">
                <div className="h-8 w-8 rounded-full bg-accent/15 text-accent font-display font-bold text-xs grid place-items-center">
                  {initials}
                </div>
                <div className="hidden sm:block leading-tight">
                  <div className="text-xs font-semibold text-navy-950 dark:text-white">
                    {session.user.display_name}
                  </div>
                  <div className="text-[11px] text-muted">{session.role_label || 'User'}</div>
                </div>
              </div>
            )}
          </div>
        </header>
        <div className="p-5 sm:p-6 lg:p-7 max-w-[1600px] w-full mx-auto flex-1 space-y-5">
          {error && (
            <div className="mb-1 rounded-[12px] border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900 dark:border-red-900 dark:bg-red-950/40 dark:text-red-200">
              Could not load project workspace: {error}
            </div>
          )}
          {project ? (
            <div key={project.id}>
              <Outlet />
            </div>
          ) : (
            !error && <div className="text-sm text-muted py-12 text-center">Loading active project workspace…</div>
          )}
        </div>
      </main>
    </div>
  )
}
