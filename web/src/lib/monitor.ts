// What the internals column shows: endpoint fires, slots, timings and the rest, built from the
// events of each turn and, where the server can stream, from /events. Shapes: docs/events.md.

import { request, type ServerConfig, type ServerEvent } from '@/lib/api'

const KEEP_FIRES = 50
const KEEP_TIMINGS = 4
const KEEP_FRUSTRATION = 12

export type EndpointName = 'conflict_resolution' | 'food_ordering' | 'cab_booking' | 'human_handoff'

export const ENDPOINTS: Record<EndpointName, { label: string; path: string; color: string }> = {
  conflict_resolution: { label: 'Conflict resolution', path: 'POST /endpoints/conflict-resolution', color: 'var(--ep-conflict)' },
  food_ordering: { label: 'Food ordering', path: 'POST /endpoints/food-ordering', color: 'var(--ep-food)' },
  cab_booking: { label: 'Cab booking', path: 'POST /endpoints/cab-booking', color: 'var(--ep-cab)' },
  human_handoff: { label: 'Human handoff', path: 'POST /endpoints/human-handoff', color: 'var(--ep-human)' },
}

export interface Fire {
  id: string
  ts: number
  endpoint: EndpointName
  status: 'ok' | 'error'
  latency_ms: number | null
  request: Record<string, unknown> | null
  response: Record<string, unknown> | null
  source: string
}

export interface SlotsEvent {
  intent: string
  confidence: number | null
  slots: Record<string, unknown>
  missing_slots: string[]
  action: string
  reason: string
  stage: string | null
}

export interface Timings {
  stt_ms: number | null
  groq_ms: number | null
  chat_ms: number | null
  tts_ms: number | null
  total_ms: number
}

export interface DecisionEvent {
  source: 'groq' | 'stub' | 'tap'
  ms: number | null
  json: unknown
  final_action: string
  final_reason: string
}

export interface Tracked {
  /** The order, ride or ticket ID. */
  id: string
  kind: EndpointName
  title: string
  stage: string
  label: string
  stages: { name: string; label: string; at: number }[]
  progress: number
  minutes_left: number
  done: boolean
  /** Only from /api/track; until the first poll, view.booked says. */
  can_cancel?: boolean
}

export interface MonitorSnapshot {
  server: 'connecting' | 'live' | 'offline' | 'unreachable'
  fires: Fire[] // newest first
  counts: Partial<Record<EndpointName, number>>
  slots: SlotsEvent | null
  timings: (Timings & { turn: number })[] // newest first
  decision: DecisionEvent | null
  frustration: { value: number; escalated: boolean }[] // oldest first
  tracked: Tracked[] // oldest first
  /** What each endpoint answered, by the ID it issued. */
  bookings: Record<string, Record<string, unknown>>
  credits: { session: number; total: number; limit: number }
  budgetStopped: boolean
}

const EMPTY: MonitorSnapshot = {
  server: 'connecting',
  fires: [],
  counts: {},
  slots: null,
  timings: [],
  decision: null,
  frustration: [],
  tracked: [],
  bookings: {},
  credits: { session: 0, total: 0, limit: 900 },
  budgetStopped: false,
}

export class Monitor {
  private readonly listeners = new Set<() => void>()
  private snapshot = EMPTY
  private seen = new Set<string>()
  private readonly sessionId: () => string

  constructor(sessionId: () => string) {
    this.sessionId = sessionId
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  getSnapshot = () => this.snapshot

  /** Reads the server's mode and spend, and follows its event stream if it has one. */
  connect = () => {
    const closing = new AbortController()
    let stream: EventSource | null = null
    request<ServerConfig>('/api/config', { signal: closing.signal }, 8000)
      .then((config) => {
        this.set({
          server: config.offline ? 'offline' : 'live',
          credits: { ...this.snapshot.credits, total: config.total_inr, limit: config.budget_limit_inr },
        })
        if (!config.stream || closing.signal.aborted) return
        stream = new EventSource('/events')
        stream.onmessage = (e) => this.streamed(JSON.parse(e.data) as ServerEvent)
      })
      .catch(() => {
        if (!closing.signal.aborted) this.set({ server: 'unreachable' })
      })
    return () => {
      closing.abort()
      stream?.close()
    }
  }

  addTurn(events: ServerEvent[]) {
    for (const event of events) this.add(event)
  }

  addTracked(items: Tracked[]) {
    const byId = new Map(this.snapshot.tracked.map((t) => [t.id, t]))
    for (const item of items) byId.set(item.id, item)
    this.set({ tracked: [...byId.values()] })
  }

  hasOpenBookings = () => this.snapshot.tracked.some((t) => !t.done)

  clearFires = () => this.set({ fires: [] })

  /** A new conversation. What the server spent stays. */
  reset() {
    const { server, credits, budgetStopped } = this.snapshot
    this.seen.clear()
    this.set({ ...EMPTY, server, credits: { ...credits, session: 0 }, budgetStopped })
  }

  /** The stream carries every session. Fires and spending are shown whoever caused them. */
  private streamed(event: ServerEvent) {
    const mine = event.session_id === this.sessionId()
    if (mine || !event.type || event.type === 'budget_stop') this.add(event)
    else if (event.type === 'credits') {
      this.set({ credits: { ...this.snapshot.credits, total: event.total_inr as number } })
    }
  }

  /** The same event can arrive in the stream and in the turn's own answer. */
  private add(event: ServerEvent) {
    if (this.seen.has(event.id)) return
    this.seen.add(event.id)
    const now = this.snapshot
    const as = <T>() => event as unknown as T
    switch (event.type) {
      case undefined:
        if (String(event.endpoint) in ENDPOINTS) this.addFire(as<Fire>())
        break
      case 'slots':
        this.set({ slots: as<SlotsEvent>() })
        break
      case 'timings': {
        const turn = (now.timings[0]?.turn ?? 0) + 1
        this.set({ timings: [{ ...as<Timings>(), turn }, ...now.timings].slice(0, KEEP_TIMINGS) })
        break
      }
      case 'decision':
        this.set({ decision: as<DecisionEvent>() })
        break
      case 'frustration':
        this.set({
          frustration: [...now.frustration, as<{ value: number; escalated: boolean }>()].slice(-KEEP_FRUSTRATION),
        })
        break
      case 'tracking':
        this.addTracked([{ ...as<Tracked>(), id: String(event.item_id) }])
        break
      case 'credits':
        this.set({
          credits: { ...now.credits, session: event.session_inr as number, total: event.total_inr as number },
        })
        break
      case 'budget_stop':
        this.set({ budgetStopped: true })
        break
    }
  }

  private addFire(fire: Fire) {
    const now = this.snapshot
    const id = fire.response?.order_id ?? fire.response?.ride_id
    this.set({
      fires: [fire, ...now.fires].slice(0, KEEP_FIRES),
      counts: { ...now.counts, [fire.endpoint]: (now.counts[fire.endpoint] ?? 0) + 1 },
      ...(typeof id === 'string' ? { bookings: { ...now.bookings, [id]: fire.response! } } : {}),
    })
  }

  private set(patch: Partial<MonitorSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch }
    for (const listener of this.listeners) listener()
  }
}
