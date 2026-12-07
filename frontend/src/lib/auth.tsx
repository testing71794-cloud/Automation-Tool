import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { ApiError, api, setUnauthorizedHandler, type AuthSession } from '@/lib/api'

type AuthContextValue = {
  session: AuthSession | null
  loading: boolean
  error: string | null
  backendOffline: boolean
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [backendOffline, setBackendOffline] = useState(false)

  const refresh = useCallback(async () => {
    try {
      setSession(await api.authMe())
      setError(null)
      setBackendOffline(false)
    } catch (e: unknown) {
      setSession(null)
      const status = e instanceof ApiError ? e.status : -1
      if (status === 0 || status === 502 || status === 503 || status === 504) {
        setBackendOffline(true)
        setError(String((e as Error).message || e))
      } else {
        setBackendOffline(false)
        setError(null)
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setSession(null)
      if (window.location.pathname !== '/login') {
        window.location.assign('/login')
      }
    })
    return () => setUnauthorizedHandler(null)
  }, [])

  const login = async (email: string, password: string) => {
    const next = await api.authLogin(email, password)
    setSession(next)
    setError(null)
    setBackendOffline(false)
  }

  const logout = async () => {
    await api.authLogout()
    setSession(null)
  }

  return (
    <AuthContext.Provider value={{ session, loading, error, backendOffline, login, logout, refresh }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}