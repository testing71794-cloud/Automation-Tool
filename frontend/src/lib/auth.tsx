import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, setUnauthorizedHandler, type AuthSession } from '@/lib/api'

type AuthContextValue = {
  session: AuthSession | null
  loading: boolean
  error: string | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setSession(await api.authMe())
      setError(null)
    } catch (e: unknown) {
      setSession(null)
      setError(null)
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
    setSession(await api.authLogin(email, password))
    setError(null)
  }

  const logout = async () => {
    await api.authLogout()
    setSession(null)
  }

  return (
    <AuthContext.Provider value={{ session, loading, error, login, logout, refresh }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}