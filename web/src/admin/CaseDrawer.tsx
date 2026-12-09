import { useEffect, useState } from 'react'
import { ApiError, api, type CaseRow } from '../lib/api'
import { formatMoney, minorToInput, parseMinor } from '../lib/money'
import { Button, ErrorNote, Loading, StatusBadge, inputClass } from '../ui'
import { useLoad, useSession } from './session'
import { ruleLabel } from '../lib/labels'

export function CaseDrawer({
  row,
  onClose,
  onDecided,
}: {
  row: CaseRow
  onClose: () => void
  onDecided: (message: string) => void
}) {
  const session = useSession()
  const detail = useLoad(() => api.getCase(session.key, row.thread_id), `case:${row.thread_id}`)
  const [typed, setTyped] = useState<string | null>(null) // null: not edited, use the default
  const [deciding, setDeciding] = useState<'approve' | 'reject' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const money = (minor: number) => formatMoney(minor, row.currency)

  const eligible = detail.data?.eligible ?? row.amount_cents
  const amountText = typed ?? minorToInput(Math.min(detail.data?.amount ?? eligible, eligible))
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const amount = parseMinor(amountText)
  const amountError =
    amount === null ? 'Enter an amount like 749.50' :
    amount <= 0 ? 'Amount must be more than zero' :
    amount > eligible ? `At most ${money(eligible)} (the eligible amount)` : null

  async function decide(approve: boolean) {
    setDeciding(approve ? 'approve' : 'reject')
    setError(null)
    try {
      const verdict = approve
        ? { approve, amount: amount ?? undefined, reviewer: session.reviewer }
        : { approve, reviewer: session.reviewer }
      const result = await api.decide(session.key, row.thread_id, verdict)
      onDecided(`Order #${row.order_id}: ${result.status === 'refunded' ? 'refunded' : result.status.replace('_', ' ')}.`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        onDecided(`Order #${row.order_id} was already decided; the queue has been refreshed.`)
        return
      }
      setError(session.handleError(err))
    } finally {
      setDeciding(null)
    }
  }

  const data = detail.data
  return (
    <div className="fixed inset-0 z-10 flex justify-end bg-slate-900/30" onClick={onClose}>
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`Order ${row.order_id}`}
        onClick={(e) => e.stopPropagation()}
        className="h-full w-full max-w-xl space-y-6 overflow-y-auto bg-white p-6 shadow-xl"
      >
        <header className="flex items-start justify-between">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">Order #{row.order_id}</h2>
            <p className="text-sm text-slate-500">{row.customer_email}</p>
          </div>
          <Button variant="secondary" onClick={onClose} aria-label="Close">Close</Button>
        </header>

        {detail.loading && <Loading />}
        {detail.error && <ErrorNote message={detail.error} onRetry={detail.reload} />}
        {data && (
          <>
            <Section title="Why it needs review">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <Fact label="Rule">{ruleLabel(data.rule)}</Fact>
                <Fact label="Reason">{data.reason ?? '—'}</Fact>
                <Fact label="Requested">{data.amount != null ? money(data.amount) : '—'}</Fact>
                <Fact label="Eligible">{data.eligible != null ? money(data.eligible) : '—'}</Fact>
                <Fact label="Refunds, last 30 days">{data.history_30d ?? '—'}</Fact>
                <Fact label="Already refunded">{data.prior_refunded != null ? money(data.prior_refunded) : '—'}</Fact>
              </dl>
            </Section>

            <Section title="Customer message">
              <blockquote className="whitespace-pre-line rounded-lg bg-slate-50 p-3 text-sm text-slate-700">{data.text}</blockquote>
            </Section>

            {data.order && (
              <Section title="Order">
                <ul className="divide-y divide-slate-100 text-sm">
                  {data.order.line_items.map((item, i) => (
                    <li key={i} className="flex justify-between py-1.5">
                      <span>{item.quantity} × {item.product_type}</span>
                      <span className="tabular-nums">{money(item.price * item.quantity - item.discount)}</span>
                    </li>
                  ))}
                  <li className="flex justify-between py-1.5 text-slate-500"><span>Shipping</span><span className="tabular-nums">{money(data.order.shipping)}</span></li>
                  <li className="flex justify-between py-1.5 font-semibold"><span>Total</span><span className="tabular-nums">{money(data.order.total)}</span></li>
                </ul>
                <p className="mt-2 text-xs text-slate-500">
                  Payment: {data.order.financial_status}
                  {data.order.delivered_at && ` · delivered ${new Date(data.order.delivered_at).toLocaleDateString()}`}
                </p>
              </Section>
            )}

            <Section title="Timeline">
              <ol className="space-y-2 border-l border-slate-200 pl-4 text-sm">
                {data.audit.map((step, i) => (
                  <li key={i}>
                    <span className="font-medium text-slate-900">{step.node}</span>{' '}
                    <span className="text-xs text-slate-400">{new Date(step.ts).toLocaleTimeString()}</span>
                    <pre className="mt-0.5 overflow-x-auto text-xs text-slate-500">{JSON.stringify(step.payload)}</pre>
                  </li>
                ))}
              </ol>
            </Section>

            {data.pending ? (
              <Section title="Decision">
                <label className="block space-y-1.5">
                  <span className="text-sm text-slate-700">Refund amount ({row.currency.toUpperCase()})</span>
                  <input
                    inputMode="decimal"
                    value={amountText}
                    onChange={(e) => setTyped(e.target.value)}
                    aria-invalid={amountError !== null}
                    className={inputClass}
                  />
                  {amountError && <span className="block text-xs text-rose-700">{amountError}</span>}
                </label>
                {error && <div className="mt-3"><ErrorNote message={error} /></div>}
                <div className="mt-4 flex gap-3">
                  <Button onClick={() => decide(true)} disabled={deciding !== null || amountError !== null}>
                    {deciding === 'approve' ? 'Refunding…' : `Approve ${amount !== null && !amountError ? money(amount) : ''}`}
                  </Button>
                  <Button variant="danger" onClick={() => decide(false)} disabled={deciding !== null}>
                    {deciding === 'reject' ? 'Rejecting…' : 'Reject'}
                  </Button>
                </div>
              </Section>
            ) : (
              <p className="flex items-center gap-2 text-sm text-slate-600">
                Already decided <StatusBadge status={data.status} />
              </p>
            )}
          </>
        )}
      </aside>
    </div>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</h3>
      {children}
    </section>
  )
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-slate-500">{label}</dt>
      <dd className="text-slate-900">{children}</dd>
    </>
  )
}
