// Fields read from POST /api/v2/review/decisions/performance.
// Money remains a decimal string until it is displayed.
type Amount = string | null

export interface Distribution {
  count: number
  median: Amount
  better: number
  equal: number
  worse: number
}

export interface Decision {
  id: number
  side: 'buy' | 'sell'
  visible_at: number
  channel: string | null
  vs_hold: Amount
  vs_plan: Amount
  actual: Amount
  reason: string | null
  plan_note?: string | null
  actual_note: string | null
}

export interface Report {
  total: number
  truncated: boolean
  pending: number
  missing: number
  vs_hold: Distribution
  vs_plan: Distribution
  actual: Distribution
  rows: Decision[]
}
