import { useState } from 'react'
import { api, type CaseRow } from '../lib/api'
import { age, formatMoney } from '../lib/money'
import { Button, ErrorNote, Loading } from '../ui'
import { CaseDrawer } from './CaseDrawer'
import { useSession, usePaged } from './session'
import { ruleLabel } from '../lib/labels'
import { Empty, Table } from './Table'

export function PendingTab() {
  const { key } = useSession()
  const queue = usePaged((cursor) => api.listPending(key, cursor), 'pending')
  const [open, setOpen] = useState<CaseRow | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-500">Cases the policy sent to a person, oldest first.</p>
        <Button variant="secondary" onClick={queue.reload} disabled={queue.loading}>Refresh</Button>
      </div>
      {notice && <p role="status" className="rounded-lg bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{notice}</p>}
      {queue.error && <ErrorNote message={queue.error} onRetry={queue.reload} />}
      <Table head={['Order', 'Email', 'Amount', 'Rule', 'Waiting']}>
        {queue.items.map((row) => (
          <tr
            key={row.thread_id}
            onClick={() => setOpen(row)}
            className="cursor-pointer hover:bg-slate-50"
          >
            <td className="px-4 py-3 font-medium text-slate-900">
              <button type="button" className="hover:underline" onClick={() => setOpen(row)}>#{row.order_id}</button>
            </td>
            <td className="px-4 py-3 text-slate-600">{row.customer_email}</td>
            <td className="px-4 py-3 tabular-nums">{formatMoney(row.amount_cents, row.currency)}</td>
            <td className="px-4 py-3 text-slate-600">{ruleLabel(row.decision_rule)}</td>
            <td className="px-4 py-3 text-slate-500">{age(row.created_at)}</td>
          </tr>
        ))}
        {!queue.loading && !queue.error && queue.items.length === 0 && (
          <Empty colSpan={5}>Nothing waiting for review.</Empty>
        )}
      </Table>
      {queue.loading && <Loading />}
      {queue.hasMore && !queue.loading && <Button variant="secondary" onClick={queue.loadMore}>Load more</Button>}
      {open && (
        <CaseDrawer
          row={open}
          onClose={() => setOpen(null)}
          onDecided={(message) => {
            setOpen(null)
            setNotice(message)
            queue.reload()
          }}
        />
      )}
    </div>
  )
}
