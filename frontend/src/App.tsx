import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { DashboardPage } from '@/pages/DashboardPage'
import { ProjectsPage } from '@/pages/ProjectsPage'
import { AutomationWorkflowPage } from '@/pages/AutomationWorkflowPage'
import { FigmaFlowPage } from '@/pages/FigmaFlowPage'
import { ClarificationsPage } from '@/pages/ClarificationsPage'
import { TestCasesPage } from '@/pages/TestCasesPage'
import { LocatorsPage } from '@/pages/LocatorsPage'
import { ScriptsPage } from '@/pages/ScriptsPage'
import { ExecutionPage } from '@/pages/ExecutionPage'
import { ReportsPage } from '@/pages/ReportsPage'
import { KnowledgeBasePage } from '@/pages/KnowledgeBasePage'
import { LoginPage } from '@/pages/LoginPage'
import { SettingsPage } from '@/pages/SettingsPage'
import { AuthProvider, useAuth } from '@/lib/auth'
import { ProjectProvider } from '@/lib/project'

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { session, loading } = useAuth()
  const location = useLocation()
  if (loading) return <div className="min-h-screen grid place-items-center text-muted">Loading…</div>
  if (!session) return <Navigate to="/login" state={{ from: location.pathname }} replace />
  return <>{children}</>
}

function AuthenticatedShell() {
  return (
    <ProjectProvider>
      <AppShell />
    </ProjectProvider>
  )
}

function PortalRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <AuthenticatedShell />
          </RequireAuth>
        }
      >
        <Route path="/" element={<DashboardPage />} />
        <Route path="/projects" element={<ProjectsPage />} />
        <Route path="/workflow" element={<AutomationWorkflowPage />} />
        <Route path="/figma-flow" element={<FigmaFlowPage />} />
        <Route path="/clarifications" element={<ClarificationsPage />} />
        <Route path="/test-cases" element={<TestCasesPage />} />
        <Route path="/locators" element={<LocatorsPage />} />
        <Route path="/scripts" element={<ScriptsPage />} />
        <Route path="/execution" element={<ExecutionPage />} />
        <Route path="/reports" element={<ReportsPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/settings/knowledge" element={<KnowledgeBasePage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <PortalRoutes />
      </BrowserRouter>
    </AuthProvider>
  )
}