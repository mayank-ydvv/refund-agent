import { describe, expect, it } from 'vitest'
import { apiBase } from './api'

describe('apiBase', () => {
  it('defaults to the local API', () => expect(apiBase(undefined)).toBe('http://localhost:8000'))
  it('adds https to a bare host', () =>
    expect(apiBase('refund-agent-api.onrender.com')).toBe('https://refund-agent-api.onrender.com'))
  it('keeps an explicit scheme and drops a trailing slash', () =>
    expect(apiBase('http://localhost:9000/')).toBe('http://localhost:9000'))
})
