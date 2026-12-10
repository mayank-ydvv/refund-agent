/** Typed calls to the refund API. The admin key is passed per call, never stored. */

/** Render passes the API's bare host (`x.onrender.com`); anything without a scheme is https. */
export function apiBase(raw: string | undefined): string {
  const url = (raw ?? 'http://localhost:8000').replace(/\/+$/, '')
  return url.includes('://') ? url : `https://${url}`
}

const BASE = apiBase(import.meta.env.VITE_API_URL)

export type TicketStatus = 'refunded' | 'pending_review' | 'rejected' | 'error' | 'failed'
export type RefundStatus = 'pending_review' | 'refunding' | 'refunded' | 'rejected' | 'failed'

export interface Ticket {
  thread_id: string
  status: TicketStatus
  message: string
  amount?: number | null
}

export interface CaseRow {
  order_id: string
  thread_id: string
  customer_email: string
  amount_cents: number
  currency: string
  status: RefundStatus
  reason_category: string | null
  decision_rule: string | null
  stripe_refund_id: string | null
  reviewed_by: string | null
  created_at: string
  updated_at: string
}

export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

export interface LineItem {
  product_type: string
  price: number
  quantity: number
  discount: number
}

export interface AuditStep {
  node: string
  payload: Record<string, unknown>
  ts: string
}

export interface CaseDetail extends Ticket {
  pending: boolean
  email: string | null
  text: string | null
  reason: string | null
  rule: string | null
  eligible: number | null
  history_30d: number | null
  prior_refunded: number | null
  reviewed_by: string | null
  error: string | null
  order: {
    order_id: string
    financial_status: string
    delivered_at: string | null
    line_items: LineItem[]
    shipping: number
    total: number
  } | null
  audit: AuditStep[]
}

export interface Stats {
  by_status: Partial<Record<RefundStatus, { count: number; amount_cents: number }>>
  automation_rate: number | null
  total_refunded_cents: number
  currency: string
  top_rules: { rule: string; count: number }[]
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

const MESSAGES: Record<number, string> = {
  401: 'The admin key was rejected.',
  404: 'Not found.',
  409: 'This case was already decided.',
  422: 'Please check the form and try again.',
  429: 'Too many requests. Please wait a minute and try again.',
}

async function request<T>(
  path: string,
  options: { method?: 'GET' | 'POST'; body?: unknown; adminKey?: string } = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  if (options.adminKey) headers['X-Admin-Key'] = options.adminKey
  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    })
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.")
  }
  if (!response.ok) {
    throw new ApiError(
      response.status,
      MESSAGES[response.status] ?? 'Something went wrong on our side. Please try again.',
    )
  }
  return (await response.json()) as T
}

function query(params: Record<string, string | null | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value) search.set(key, value)
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  submitTicket: (text: string, email: string) =>
    request<Ticket>('/refund-requests', { method: 'POST', body: { text, email } }),
  getTicket: (threadId: string) =>
    request<Ticket>(`/refund-requests/${encodeURIComponent(threadId)}`),
  listPending: (adminKey: string, cursor?: string | null) =>
    request<Page<CaseRow>>(`/reviews${query({ cursor })}`, { adminKey }),
  getCase: (adminKey: string, threadId: string) =>
    request<CaseDetail>(`/reviews/${encodeURIComponent(threadId)}`, { adminKey }),
  decide: (
    adminKey: string,
    threadId: string,
    verdict: { approve: boolean; amount?: number; reviewer: string },
  ) =>
    request<Ticket>(`/reviews/${encodeURIComponent(threadId)}`, {
      method: 'POST',
      body: verdict,
      adminKey,
    }),
  listRefunds: (adminKey: string, status?: RefundStatus | null, cursor?: string | null) =>
    request<Page<CaseRow>>(`/refunds${query({ status, cursor })}`, { adminKey }),
  stats: (adminKey: string) => request<Stats>('/stats', { adminKey }),
}
