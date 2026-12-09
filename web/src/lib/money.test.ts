import { describe, expect, it } from 'vitest'
import { age, formatMoney, minorToInput, parseMinor } from './money'

describe('parseMinor', () => {
  it.each([
    ['749', 74900],
    ['749.5', 74950],
    ['749.50', 74950],
    [' 0.07 ', 7],
    ['0', 0],
  ])('%s → %i', (input, minor) => expect(parseMinor(input)).toBe(minor))

  it.each(['', '-1', '1.234', '1e3', 'abc', '1,000', '.5', '1234567890'])(
    'rejects %j',
    (input) => expect(parseMinor(input)).toBeNull(),
  )

  it('never goes through floats', () => {
    expect(parseMinor('0.29')).toBe(29) // 0.29 * 100 = 28.999999999999996
  })
})

it('minorToInput round-trips', () => {
  for (const minor of [0, 5, 99, 100, 74950, 505000]) {
    expect(parseMinor(minorToInput(minor))).toBe(minor)
  }
})

it('formatMoney uses the currency', () => {
  expect(formatMoney(74950, 'inr')).toBe('₹749.50')
  expect(formatMoney(1050, 'usd')).toBe('$10.50')
})

it('age is coarse', () => {
  const now = new Date('2026-12-09T12:00:00Z')
  expect(age('2026-12-09T11:59:15Z', now)).toBe('45s')
  expect(age('2026-12-09T11:48:00Z', now)).toBe('12m')
  expect(age('2026-12-09T09:00:00Z', now)).toBe('3h')
  expect(age('2026-12-07T12:00:00Z', now)).toBe('2d')
})
