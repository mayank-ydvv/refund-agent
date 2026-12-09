import type { ReactNode } from 'react'
import type { RefundStatus, TicketStatus } from './lib/api'

const BADGES: Record<TicketStatus | RefundStatus, { label: string; tone: string }> = {
  refunded: { label: 'Refunded', tone: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20' },
  pending_review: { label: 'Under review', tone: 'bg-amber-50 text-amber-800 ring-amber-600/20' },
  refunding: { label: 'Refunding', tone: 'bg-sky-50 text-sky-700 ring-sky-600/20' },
  rejected: { label: 'Declined', tone: 'bg-slate-100 text-slate-700 ring-slate-500/20' },
  failed: { label: 'Refund failed', tone: 'bg-rose-50 text-rose-700 ring-rose-600/20' },
  error: { label: "Couldn't process", tone: 'bg-rose-50 text-rose-700 ring-rose-600/20' },
}

export function StatusBadge({ status }: { status: TicketStatus | RefundStatus }) {
  const { label, tone } = BADGES[status]
  return (
    <span className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${tone}`}>
      {label}
    </span>
  )
}

export function ErrorNote({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-center justify-between gap-4 rounded-lg bg-rose-50 px-4 py-3 text-sm text-rose-800">
      <span>{message}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="font-medium underline underline-offset-2">
          Retry
        </button>
      )}
    </div>
  )
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-6 text-sm text-slate-500">
      <span className="size-4 animate-spin rounded-full border-2 border-slate-300 border-t-slate-600" />
      {label}
    </div>
  )
}

export function Button({
  children,
  variant = 'primary',
  ...props
}: { children: ReactNode; variant?: 'primary' | 'secondary' | 'danger' } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  const tones = {
    primary: 'bg-slate-900 text-white hover:bg-slate-700',
    secondary: 'bg-white text-slate-900 ring-1 ring-inset ring-slate-300 hover:bg-slate-50',
    danger: 'bg-rose-600 text-white hover:bg-rose-500',
  }
  return (
    <button
      type="button"
      {...props}
      className={`rounded-lg px-3.5 py-2 text-sm font-semibold shadow-sm transition disabled:cursor-not-allowed disabled:opacity-50 ${tones[variant]} ${props.className ?? ''}`}
    >
      {children}
    </button>
  )
}

export const inputClass =
  'block w-full rounded-lg border-0 px-3 py-2 text-sm text-slate-900 shadow-sm ring-1 ring-inset ring-slate-300 placeholder:text-slate-400 focus:ring-2 focus:ring-inset focus:ring-slate-900'
