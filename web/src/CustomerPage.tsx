import { type FormEvent, useEffect, useState } from 'react'
import { ApiError, api, type Ticket } from './lib/api'
import { Button, ErrorNote, StatusBadge, inputClass } from './ui'

const POLL_MS = 5000

export function CustomerPage() {
  const [email, setEmail] = useState('')
  const [text, setText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ticket, setTicket] = useState<Ticket | null>(null)
  const [pollError, setPollError] = useState(false)

  // While a human reviews the case, check back every 5 s; stop once it's decided.
  const threadId = ticket?.thread_id
  const underReview = ticket?.status === 'pending_review'
  useEffect(() => {
    if (!threadId || !underReview) return
    const timer = setInterval(() => {
      api.getTicket(threadId).then(
        (next) => {
          setPollError(false)
          setTicket(next)
        },
        () => setPollError(true),
      )
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [threadId, underReview])

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      setTicket(await api.submitTicket(text, email))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Something went wrong. Please try again.')
    } finally {
      setSubmitting(false)
    }
  }

  if (ticket) {
    return (
      <section className="space-y-4 rounded-2xl bg-white p-6 shadow-sm ring-1 ring-slate-200">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-slate-900">Your request</h2>
          <StatusBadge status={ticket.status} />
        </div>
        <p className="whitespace-pre-line text-slate-700">{ticket.message}</p>
        {underReview && (
          <p className="text-sm text-slate-500">
            {pollError
              ? "We couldn't check for updates just now; we'll keep trying."
              : 'A member of our team is reviewing this. This page updates automatically.'}
          </p>
        )}
        <p className="text-xs text-slate-400">Reference: {ticket.thread_id}</p>
        <Button variant="secondary" onClick={() => setTicket(null)}>
          Submit another request
        </Button>
      </section>
    )
  }

  return (
    <form onSubmit={submit} className="space-y-5 rounded-2xl bg-white p-6 shadow-sm ring-1 ring-slate-200">
      <div>
        <h2 className="text-lg font-semibold text-slate-900">Request a refund</h2>
        <p className="mt-1 text-sm text-slate-500">
          Tell us your order number and what went wrong. Most requests are answered right away.
        </p>
      </div>
      <label className="block space-y-1.5">
        <span className="text-sm font-medium text-slate-700">Email used for the order</span>
        <input
          type="email"
          required
          maxLength={254}
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className={inputClass}
          placeholder="you@example.com"
        />
      </label>
      <label className="block space-y-1.5">
        <span className="text-sm font-medium text-slate-700">Message</span>
        <textarea
          required
          maxLength={2000}
          rows={5}
          value={text}
          onChange={(e) => setText(e.target.value)}
          className={inputClass}
          placeholder="Order #1026 arrived with a cracked screen. I'd like a refund."
        />
        <span className="block text-right text-xs text-slate-400">{text.length}/2000</span>
      </label>
      {error && <ErrorNote message={error} />}
      <Button type="submit" disabled={submitting} className="w-full">
        {submitting ? 'Checking your order… this can take up to a minute' : 'Send request'}
      </Button>
    </form>
  )
}
