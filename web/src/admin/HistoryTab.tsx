import { useState } from 'react'
import { api, type RefundStatus } from '../lib/api'
import { formatMoney } from '../lib/money'
import { Button, ErrorNote, Loading, StatusBadge, inputClass } from '../ui'
import { useSession, usePaged } from './session'
import { ruleLabel } from '../lib/labels'
import { Empty, Table } from './Table'

const FILTERS: (RefundStatus | '')[] = ['', 'refunded', 'pending_review', 'refunding', 'rejected', 'failed']

export function HistoryTab() {
  const { key } = useSession()
  const [status, setStatus] = useState<RefundStatus | ''>('')
  const history = usePaged((cursor) => api.listRefunds(key, status || null, cursor), `history:${status}`)

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4">
        <label className="flex items-center gap-2 text-sm text-slate-600">
          Status
          <select value={status} onChange={(e) => setStatus(e.target.value as RefundStatus | '')} className={`${inputClass} w-44`}>
            {FILTERS.map((s) => (
              <option key={s} value={s}>{s ? s.replace('_', ' ') : 'All'}</option>
            ))}
          </select>
        </label>
        <Button variant="secondary" onClick={history.reload} disabled={history.loading}>Refresh</Button>
      </div>
      {history.error && <ErrorNote message={history.error} onRetry={history.reload} />}
      <Table head={['Order', 'Email', 'Amount', 'Status', 'Rule', 'Reviewer', 'Updated']}>
        {history.items.map((row) => (
          <tr key={row.order_id}>
            <td className="px-4 py-3 font-medium text-slate-900">#{row.order_id}</td>
            <td className="px-4 py-3 text-slate-600">{row.customer_email}</td>
            <td className="px-4 py-3 tabular-nums">{formatMoney(row.amount_cents, row.currency)}</td>
            <td className="px-4 py-3"><StatusBadge status={row.status} /></td>
            <td className="px-4 py-3 text-slate-600">{ruleLabel(row.decision_rule)}</td>
            <td className="px-4 py-3 text-slate-600">{row.reviewed_by ?? 'automated'}</td>
            <td className="px-4 py-3 text-slate-500">{new Date(row.updated_at).toLocaleString()}</td>
          </tr>
        ))}
        {!history.loading && !history.error && history.items.length === 0 && <Empty colSpan={7}>No refunds yet.</Empty>}
      </Table>
      {history.loading && <Loading />}
      {history.hasMore && !history.loading && <Button variant="secondary" onClick={history.loadMore}>Load more</Button>}
    </div>
  )
}
