import { type FormEvent, useCallback, useMemo, useState } from 'react'
import { ApiError } from '../lib/api'
import { Button, inputClass } from '../ui'
import { HistoryTab } from './HistoryTab'
import { PendingTab } from './PendingTab'
import { type AdminSession, SessionContext, errorText } from './session'
import { StatsTab } from './StatsTab'

const TABS = { pending: 'Pending', history: 'History', stats: 'Stats' } as const
type Tab = keyof typeof TABS

export function AdminPage() {
  // Kept in React state only: gone on reload, never written to storage or the URL.
  const [credentials, setCredentials] = useState<{ key: string; reviewer: string } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('pending')

  const handleError = useCallback((err: unknown) => {
    if (err instanceof ApiError && err.status === 401) {
      setCredentials(null)
      setNotice('That admin key was rejected. Please enter it again.')
    }
    return errorText(err)
  }, [])

  const session = useMemo<AdminSession | null>(
    () => credentials && { ...credentials, handleError },
    [credentials, handleError],
  )

  if (!session) {
    return <KeyGate notice={notice} onSubmit={(c) => { setNotice(null); setCredentials(c) }} />
  }

  return (
    <SessionContext.Provider value={session}>
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <nav className="flex gap-1 rounded-lg bg-slate-200/70 p-1" aria-label="Dashboard">
            {(Object.keys(TABS) as Tab[]).map((name) => (
              <button
                key={name}
                type="button"
                onClick={() => setTab(name)}
                aria-current={tab === name ? 'page' : undefined}
                className={`rounded-md px-3 py-1.5 text-sm font-medium ${
                  tab === name ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {TABS[name]}
              </button>
            ))}
          </nav>
          <div className="flex items-center gap-3 text-sm text-slate-500">
            Signed in as {session.reviewer}
            <Button variant="secondary" onClick={() => setCredentials(null)}>
              Lock
            </Button>
          </div>
        </div>
        {tab === 'pending' && <PendingTab />}
        {tab === 'history' && <HistoryTab />}
        {tab === 'stats' && <StatsTab />}
      </div>
    </SessionContext.Provider>
  )
}

function KeyGate({
  notice,
  onSubmit,
}: {
  notice: string | null
  onSubmit: (c: { key: string; reviewer: string }) => void
}) {
  const [key, setKey] = useState('')
  const [reviewer, setReviewer] = useState('')

  function submit(event: FormEvent) {
    event.preventDefault()
    onSubmit({ key, reviewer: reviewer.trim() })
  }

  return (
    <form onSubmit={submit} className="mx-auto max-w-sm space-y-4 rounded-2xl bg-white p-6 shadow-sm ring-1 ring-slate-200">
      <h2 className="text-lg font-semibold text-slate-900">Admin dashboard</h2>
      {notice && <p role="alert" className="text-sm text-rose-700">{notice}</p>}
      <label className="block space-y-1.5">
        <span className="text-sm font-medium text-slate-700">Your name (recorded on decisions)</span>
        <input required maxLength={100} value={reviewer} onChange={(e) => setReviewer(e.target.value)} className={inputClass} />
      </label>
      <label className="block space-y-1.5">
        <span className="text-sm font-medium text-slate-700">Admin key</span>
        <input required type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} className={inputClass} />
      </label>
      <Button type="submit" className="w-full">Open dashboard</Button>
      <p className="text-xs text-slate-400">The key stays in this tab's memory only.</p>
    </form>
  )
}
