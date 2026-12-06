import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, setScopedProject, type Project } from '@/lib/api'

type ProjectContextValue = {
  project: Project | null
  projects: Project[]
  error: string | null
  switchProject: (id: number) => Promise<void>
  createProject: (name: string) => Promise<void>
  refresh: () => Promise<void>
}

const ProjectContext = createContext<ProjectContextValue | null>(null)

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [project, setProject] = useState<Project | null>(null)
  const [projects, setProjects] = useState<Project[]>([])
  const [error, setError] = useState<string | null>(null)

  const apply = (active: Project) => {
    setScopedProject(active.id)
    setProject(active)
  }

  const refresh = useCallback(async () => {
    const [active, all] = await Promise.all([api.activeProject(), api.projects()])
    apply(active)
    setProjects(all)
  }, [])

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)))
  }, [refresh])

  const switchProject = async (id: number) => {
    apply(await api.activateProject(id))
    setProjects(await api.projects())
  }

  const createProject = async (name: string) => {
    apply(await api.createProject({ name, activate: true }))
    setProjects(await api.projects())
  }

  return (
    <ProjectContext.Provider value={{ project, projects, error, switchProject, createProject, refresh }}>
      {children}
    </ProjectContext.Provider>
  )
}

export function useProject(): ProjectContextValue {
  const ctx = useContext(ProjectContext)
  if (!ctx) throw new Error('useProject must be used inside ProjectProvider')
  return ctx
}

/** localStorage key for the "selected cases" hand-off, kept separate per project. */
export function selectedCasesKey(projectId: number | undefined) {
  return projectId == null ? 'map-selected-cases' : `map-selected-cases:${projectId}`
}
