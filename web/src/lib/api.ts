// The server's turn API. Shapes: app/pipeline.py, app/selling.py build_view, docs/events.md.

export interface ViewAction {
  type: string
  value?: unknown
}

export interface View {
  task: 'cab_booking' | 'food_ordering' | null
  stage: 'collecting' | 'quoting' | 'offering' | 'confirming' | 'booked' | null
  ask: { key: string; text: string } | null
  chips: { label: string; action: ViewAction }[]
  options: {
    id: string
    title: string
    subtitle: string
    price_inr: number
    over_budget: boolean
    recommended: boolean
    /** null: it can't be picked, for example a cab too small for this trip. */
    action: ViewAction | null
  }[]
  offer: { id: string; title: string; price_inr: number; accept: ViewAction; decline: ViewAction } | null
  cart: {
    lines: { id: string; name: string; qty: number; price_inr: number }[]
    fee_inr: number
    total_inr: number
  } | null
  ride: {
    pickup: string
    drop: string
    time: string
    vehicle: string
    fare_inr: number
    passengers: number | null
    luggage: number | null
  } | null
  route?: { pickup: string | null; drop: string | null } | null
  prefs: {
    budget_inr: number | null
    diet: string | null
    spice: string | null
    allergies: string[] | null
    passengers: number | null
    luggage: number | null
    payment: string | null
    note: string | null
  }
  booked: { id: string; kind: string; title: string; total_inr: number | null; can_cancel: boolean }[]
}

export interface ServerEvent {
  id: string
  /** Unix seconds. */
  ts: number
  session_id?: string | null
  type?: string
  [key: string]: unknown
}

export interface TurnResponse {
  transcript: string
  reply: string | null
  audio?: string | null
  events: ServerEvent[]
  paused: boolean
  /** True when the user said farewell and the call should disconnect after TTS completes. */
  /** True when background noise / unrelated chatter was ignored without changing state. */
  ignored?: boolean
  continue_listening?: boolean
  pause_silence?: boolean
  end_call?: boolean
  language?: string
  heard_nothing?: boolean
  view?: View
  state?: string
}

export interface AgentMessages {
  paused: boolean
  messages: { id: string; ts: number; from: 'agent' | 'system'; text: string }[]
}

/** What a saved session file holds. The signed `state` is left out: a replay never talks to the server. */
export interface SavedTurn extends Omit<TurnResponse, 'state'> {
  /** When it was shown, in ms. */
  at: number
  voice?: boolean
  /** What the customer said, as sound. Only recordings made by scripts/record_guided.py have it. */
  customer_audio?: string
}

export interface SavedSession {
  turns: SavedTurn[]
}

export interface ServerConfig {
  offline: boolean
  /** Whether the server can hold /events open. */
  stream: boolean
  total_inr: number
  budget_limit_inr: number
}

/** The server answered, but not with a turn. */
export class ServerError extends Error {}

/** No answer at all: the connection dropped, or it took too long. */
export class NetworkError extends Error {}

const TIMEOUT_MS = 60_000

export async function request<T>(url: string, init: RequestInit = {}, timeoutMs = TIMEOUT_MS): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs)
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout
  let status: number
  let body: string
  try {
    const response = await fetch(url, { ...init, signal })
    status = response.status
    body = await response.text()
  } catch (e) {
    if (init.signal?.aborted) throw e
    throw new NetworkError(String(e))
  }
  if (status < 200 || status > 299) throw new ServerError(`HTTP ${status}`)
  try {
    return JSON.parse(body) as T
  } catch {
    throw new ServerError('Unreadable answer')
  }
}

export const postJson = <T>(url: string, body: unknown, signal?: AbortSignal) =>
  request<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
