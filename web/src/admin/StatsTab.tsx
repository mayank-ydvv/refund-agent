import { api, type RefundStatus } from '../lib/api'
import { formatMoney } from '../lib/money'
import { ErrorNote, Loading, StatusBadge } from '../ui'
import { useLoad, useSession } from './session'
import { ruleLabel } from '../lib/labels'

export function StatsTab() {
  const { key } = useSession()
  const stats = useLoad(() => api.stats(key), 'stats')
  if (stats.loading) return <Loading />
  if (stats.error) return <ErrorNote message={stats.error} onRetry={stats.reload} />
  const data = stats.data
  if (!data) return null
  const money = (minor: number) => formatMoney(minor, data.currency)
  const statuses = Object.entries(data.by_status) as [RefundStatus, { count: number; amount_cents: number }][]

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-3">
        <Card label="Automation rate" value={data.automation_rate === null ? '—' : `${Math.round(data.automation_rate * 100)}%`}
          hint="Finished cases decided without a person" />
        <Card label="Total refunded" value={money(data.total_refunded_cents)} />
        <Card label="Cases" value={String(statuses.reduce((n, [, s]) => n + s.count, 0))} />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Panel title="By status">
          {statuses.length === 0 ? <p className="text-sm text-slate-500">No cases yet.</p> : (
            <ul className="divide-y divide-slate-100 text-sm">
              {statuses.map(([status, s]) => (
                <li key={status} className="flex items-center justify-between py-2">
                  <StatusBadge status={status} />
                  <span className="tabular-nums text-slate-600">{s.count} · {money(s.amount_cents)}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel title="Top rules">
          {data.top_rules.length === 0 ? <p className="text-sm text-slate-500">No decisions yet.</p> : (
            <ul className="divide-y divide-slate-100 text-sm">
              {data.top_rules.map((r) => (
                <li key={r.rule} className="flex justify-between py-2">
                  <span className="text-slate-700">{ruleLabel(r.rule)}</span>
                  <span className="tabular-nums text-slate-600">{r.count}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </div>
  )
}

function Card({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-2xl bg-white p-5 shadow-sm ring-1 ring-slate-200">
      <p className="text-sm text-slate-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums text-slate-900">{value}</p>
      {hint && <p className="mt-1 text-xs text-slate-400">{hint}</p>}
    </div>
  )
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl bg-white p-5 shadow-sm ring-1 ring-slate-200">
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</h3>
      {children}
    </section>
  )
}
