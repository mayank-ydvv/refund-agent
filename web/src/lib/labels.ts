/** "over_limit" → "over limit"; null → "—". */
export const ruleLabel = (name: string | null) => (name ? name.replaceAll('_', ' ') : '—')
