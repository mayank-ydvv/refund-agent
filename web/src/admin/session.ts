import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { ApiError, type Page } from '../lib/api'

export interface AdminSession {
  key: string
  reviewer: string
  /** Call with any request error: a 401 ends the session (the key is dropped from memory). */
  handleError: (err: unknown) => string
}

export const SessionContext = createContext<AdminSession | null>(null)

export function useSession(): AdminSession {
  const session = useContext(SessionContext)
  if (!session) throw new Error('useSession outside the admin dashboard')
  return session
}

export function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : 'Something went wrong. Please try again.'
}

interface Result<T> {
  request: string
  data?: T
  error?: string
}

/** Runs `load` whenever `request` (a string naming what to load) changes, or on `reload`.
 *  `loading` is derived: true until the result for the current request arrives. */
function useRequest<T>(load: () => Promise<T>, request: string) {
  const { handleError } = useSession()
  const latest = useRef(load)
  useEffect(() => {
    latest.current = load
  })
  const [version, setVersion] = useState(0)
  const current = `${request}#${version}`
  const [result, setResult] = useState<Result<T> | null>(null)

  useEffect(() => {
    let live = true
    latest.current().then(
      (data) => live && setResult({ request: current, data }),
      (err: unknown) => live && setResult({ request: current, error: handleError(err) }),
    )
    return () => {
      live = false
    }
  }, [current, handleError])

  const loading = result?.request !== current
  return { result, setResult, loading, current, reload: () => setVersion((v) => v + 1) }
}

export function useLoad<T>(load: () => Promise<T>, request: string) {
  const { result, loading, reload } = useRequest(load, request)
  return {
    data: loading ? null : (result?.data ?? null),
    error: loading ? null : (result?.error ?? null),
    loading,
    reload,
  }
}

/** Keyset-paginated list: first page on load, `loadMore` appends the next one. */
export function usePaged<T>(fetchPage: (cursor: string | null) => Promise<Page<T>>, request: string) {
  const { handleError } = useSession()
  const first = useRequest(() => fetchPage(null), request)
  const [more, setMore] = useState(false)
  const page = first.loading ? null : first.result

  async function loadMore() {
    const cursor = page?.data?.next_cursor
    if (!cursor) return
    setMore(true)
    try {
      const next = await fetchPage(cursor)
      first.setResult((prev) =>
        prev?.request === first.current && prev.data
          ? { ...prev, data: { items: [...prev.data.items, ...next.items], next_cursor: next.next_cursor } }
          : prev,
      )
    } catch (err) {
      first.setResult((prev) => prev && { ...prev, error: handleError(err) })
    } finally {
      setMore(false)
    }
  }

  return {
    items: page?.data?.items ?? [],
    error: page?.error ?? null,
    loading: first.loading || more,
    hasMore: Boolean(page?.data?.next_cursor),
    loadMore,
    reload: first.reload,
  }
}
