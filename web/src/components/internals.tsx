// What a developer or a curious client watches beside the call: which endpoint fired and why,
// how long each stage took, what it cost. Nothing here is part of the customer's screen.

import { type ReactNode, useRef, useState } from 'react'
import { DownloadIcon, ExternalLinkIcon, PlayIcon } from 'lucide-react'
import { Button, buttonVariants } from '@/components/ui/button'
import type { SavedSession } from '@/lib/api'
import type { Call, CallSnapshot } from '@/lib/call'
import { paise, words } from '@/lib/format'
import {
  ENDPOINTS,
  type EndpointName,
  type Fire,
  type MonitorSnapshot,
  type SlotsEvent,
  type Timings,
} from '@/lib/monitor'
import { cn } from '@/lib/utils'

const SAMPLES = [
  'Order two masala dosas from Udupi Sagar and book a cab from Koramangala to the airport',
  'Where is my food?',
  'My biryani arrived cold and an hour late, I want a refund',
  'Mujhe do paneer butter masala order karna hai',
  "This is the third time! Your service is useless, I'm furious",
  "This isn't helping, let me talk to a real person",
]

const CREDITS_INR = 1000 // what was bought; the hard stop comes from the server

const color = (value: string) => ({ '--c': value }) as React.CSSProperties
const ms = (n: number | null) => (n === null ? '–' : `${Math.round(n).toLocaleString('en-IN')} ms`)
const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString()

export function Internals({
  call,
  agent,
  monitor,
  onSent,
}: {
  call: Call
  agent: CallSnapshot
  monitor: MonitorSnapshot
  /** A sample message or a replay was started, so the call window has something to show. */
  onSent?: () => void
}) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      <Credits monitor={monitor} />
      <Endpoints monitor={monitor} />
      <div className="grid grid-cols-[repeat(auto-fit,minmax(15rem,1fr))] gap-3">
        <Slots slots={monitor.slots} />
        <StageTimings timings={monitor.timings} />
        <Decision monitor={monitor} />
        <Frustration history={monitor.frustration} />
        <Tracking monitor={monitor} />
      </div>
      <Log fires={monitor.fires} onClear={call.monitor.clearFires} />
      <Controls call={call} agent={agent} onSent={onSent} />
    </div>
  )
}

function Panel({ title, note, children }: { title: string; note?: ReactNode; children?: ReactNode }) {
  return (
    <section aria-label={title} className="bg-card min-w-0 rounded-xl border p-3">
      <h2 className="font-medium">{title}</h2>
      {note ? <p className="text-muted-foreground text-xs">{note}</p> : null}
      {children}
    </section>
  )
}

const Empty = ({ children }: { children: ReactNode }) => <p className="text-muted-foreground mt-1 text-xs">{children}</p>

// ---- spending ----

const SERVER = {
  connecting: 'Connecting…',
  live: 'Live · Sarvam',
  offline: 'Offline · no Sarvam calls',
  unreachable: 'Server not reachable',
}

function Credits({ monitor: { server, credits, budgetStopped } }: { monitor: MonitorSnapshot }) {
  const { session, total, limit } = credits
  const level = total >= limit ? 'var(--level-bad)' : total >= limit - 150 ? 'var(--level-warn)' : 'var(--stage-stt)'
  return (
    <section aria-label="Credits" className="bg-card rounded-xl border p-3" style={color(level)}>
      <div className="flex flex-wrap justify-between gap-x-3 text-xs tabular-nums">
        <span className="font-medium">{SERVER[server]}</span>
        <span>
          Session {paise(session)} · Total {paise(total)} of ₹{CREDITS_INR.toLocaleString('en-IN')}
        </span>
      </div>
      <div
        role="meter"
        aria-label="Sarvam credits spent"
        aria-valuemin={0}
        aria-valuemax={CREDITS_INR}
        aria-valuenow={total}
        className="bg-muted relative mt-2 h-2 rounded-full"
      >
        <div className="h-full rounded-full bg-(--c)" style={{ width: `${Math.min(100, (total / CREDITS_INR) * 100)}%` }} />
        <div
          title={`Hard stop at ₹${limit}`}
          className="bg-foreground absolute -top-0.5 h-3 w-0.5"
          style={{ left: `${(limit / CREDITS_INR) * 100}%` }}
        />
      </div>
      {budgetStopped ? (
        <p className="mt-2 text-xs text-(--level-bad)">
          Budget stop: replies are text only from here.
        </p>
      ) : null}
    </section>
  )
}

// ---- endpoints ----

function Endpoints({ monitor: { fires, counts } }: { monitor: MonitorSnapshot }) {
  // Opening the drawer must not flash what fired before it opened.
  const [before] = useState(() => new Set(fires.map((f) => f.id)))
  return (
    <ul className="grid grid-cols-2 gap-2">
      {(Object.keys(ENDPOINTS) as EndpointName[]).map((name) => {
        const { label, path, color: c } = ENDPOINTS[name]
        const last = fires.find((f) => f.endpoint === name)
        const latest = last !== undefined && last === fires[0]
        return (
          <li
            key={`${name} ${last?.id ?? ''}`} // a new fire restarts the flash
            style={color(c)}
            className={cn(
              'bg-card min-w-0 rounded-xl border p-3',
              latest && 'border-(--c)',
              last && !before.has(last.id) && 'animate-[endpoint-fire_1.6s_ease-out] motion-reduce:animate-none',
            )}
          >
            <p className="flex items-center gap-2 font-medium">
              <span className={cn('bg-border size-2.5 shrink-0 rounded-full', latest && 'bg-(--c)')} />
              {label}
            </p>
            <p className="text-muted-foreground mt-0.5 font-mono text-[0.6875rem] break-words">{path}</p>
            <p className="text-muted-foreground mt-1 text-xs">
              {counts[name] ?? 0} {counts[name] === 1 ? 'call' : 'calls'}
              {last ? ` · ${clock(last.ts)}` : ''}
            </p>
          </li>
        )
      })}
    </ul>
  )
}

function Log({ fires, onClear }: { fires: Fire[]; onClear: () => void }) {
  return (
    <section aria-label="Endpoint calls" className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <h2 className="font-medium">Endpoint calls</h2>
        <Button variant="ghost" size="sm" disabled={!fires.length} onClick={onClear}>
          Clear
        </Button>
      </div>
      {fires.length ? null : <Empty>No endpoint has fired yet.</Empty>}
      {fires.map((fire, i) => (
        <details
          key={fire.id}
          open={i === 0}
          style={color(fire.status === 'error' ? 'var(--level-bad)' : ENDPOINTS[fire.endpoint].color)}
          className="bg-card rounded-lg border border-l-4 border-l-(--c)"
        >
          <summary className="chatcn-focus flex cursor-pointer items-baseline gap-2 rounded-lg px-3 py-2">
            <span className="font-medium text-(--c)">{ENDPOINTS[fire.endpoint].label}</span>
            {fire.status}
            <span className="text-muted-foreground ms-auto text-xs">
              {clock(fire.ts)} · {fire.latency_ms ?? '?'} ms · {fire.source}
            </span>
          </summary>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(11rem,1fr))] gap-2 px-3 pb-3">
            <Json title="Request" value={fire.request} />
            <Json title="Response" value={fire.response} />
          </div>
        </details>
      ))}
    </section>
  )
}

function Json({ title, value }: { title: string; value: unknown }) {
  return (
    <div className="min-w-0">
      <p className="text-muted-foreground text-xs">{title}</p>
      <JsonText value={value ?? {}} />
    </div>
  )
}

function JsonText({ value }: { value: unknown }) {
  return (
    <pre
      tabIndex={0}
      className="chatcn-focus chatcn-scroll bg-muted mt-1 max-h-52 overflow-auto rounded-md p-2 font-mono text-[0.6875rem]/[1.4] break-words whitespace-pre-wrap"
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

// ---- the last turn ----

const isSet = (v: unknown) => v !== null && v !== undefined && v !== '' && !(Array.isArray(v) && !v.length)

function Slots({ slots }: { slots: SlotsEvent | null }) {
  if (!slots) return <Panel title="Slots" note="No intent yet" />
  const filled = Object.entries(slots.slots).filter(([k, v]) => isSet(v) && !slots.missing_slots.includes(k))
  const sure = slots.confidence === null ? '' : ` · ${Math.round(slots.confidence * 100)}% sure`
  return (
    <Panel title="Slots" note={`${words(slots.intent)}${sure} · ${words(slots.stage ?? slots.action)}`}>
      <dl className="mt-2 flex flex-col gap-1 text-xs">
        {filled.map(([key, value]) => (
          <div key={key} className="bg-muted flex justify-between gap-3 rounded-md px-2 py-1">
            <dt>{words(key)}</dt>
            <dd className="text-right font-medium break-words">
              {typeof value === 'object' ? JSON.stringify(value) : String(value)}
            </dd>
          </div>
        ))}
        {slots.missing_slots.map((key) => (
          <div
            key={key}
            className="flex justify-between gap-3 rounded-md px-2 py-1 text-(--level-warn) ring-1 ring-(--level-warn) ring-inset"
          >
            <dt>{words(key)}</dt>
            <dd>missing</dd>
          </div>
        ))}
      </dl>
      {filled.length || slots.missing_slots.length ? null : <Empty>No slots for this turn.</Empty>}
    </Panel>
  )
}

const STAGES: { key: Exclude<keyof Timings, 'total_ms'>; label: string; color: string }[] = [
  { key: 'stt_ms', label: 'Speech to text', color: 'var(--stage-stt)' },
  { key: 'groq_ms', label: 'Groq', color: 'var(--stage-groq)' },
  { key: 'chat_ms', label: 'Sarvam reply', color: 'var(--stage-chat)' },
  { key: 'tts_ms', label: 'Text to speech', color: 'var(--stage-tts)' },
]

function StageTimings({ timings }: { timings: MonitorSnapshot['timings'] }) {
  const last = timings[0]
  if (!last) return <Panel title="Stage timings" note="No turn timed yet" />
  const longest = Math.max(1, ...timings.map((t) => t.total_ms))
  return (
    <Panel title="Stage timings" note={`Turn ${last.turn} took ${ms(last.total_ms)}`}>
      <dl className="mt-2 flex flex-col gap-0.5 text-xs">
        {STAGES.map(({ key, label, color: c }) => (
          <div key={key} style={color(c)} className="flex items-center gap-1.5">
            <span className="size-2 rounded-xs bg-(--c)" />
            <dt>{label}</dt>
            <dd className="ms-auto tabular-nums">{ms(last[key])}</dd>
          </div>
        ))}
      </dl>
      <ol className="mt-2 flex flex-col gap-1 text-xs">
        {timings.map((t) => (
          <li key={t.turn} className="grid grid-cols-[3rem_1fr_4rem] items-center gap-2">
            <span className="text-muted-foreground">Turn {t.turn}</span>
            <span className="flex h-2 gap-px overflow-hidden rounded-full" style={{ width: `${(t.total_ms / longest) * 100}%` }}>
              {STAGES.filter(({ key }) => t[key]).map(({ key, label, color: c }) => (
                <span
                  key={key}
                  title={`${label}: ${ms(t[key])}`}
                  className="min-w-0.5 bg-(--c)"
                  style={{ ...color(c), flex: `${t[key]} 0 0` }}
                />
              ))}
            </span>
            <span className="text-muted-foreground text-right tabular-nums">{ms(t.total_ms)}</span>
          </li>
        ))}
      </ol>
    </Panel>
  )
}

const DECIDERS = { groq: 'Groq', stub: 'Keyword rules', tap: 'Button tap, no Groq call' }

function Decision({ monitor: { decision } }: { monitor: MonitorSnapshot }) {
  if (!decision) return <Panel title="Decision" note="No decision yet" />
  const { source, ms: took, json, final_action, final_reason } = decision
  return (
    <Panel
      title="Decision"
      note={`${DECIDERS[source]}${took ? ` · ${ms(took)}` : ''} · final action: ${words(final_action)}`}
    >
      <JsonText value={json ?? { action: final_action, reason: final_reason }} />
    </Panel>
  )
}

const mood = (v: number) => (v >= 0.8 ? 'Furious' : v >= 0.6 ? 'Angry' : v >= 0.3 ? 'Annoyed' : 'Calm')
const moodColor = (v: number) => (v >= 0.8 ? 'var(--level-bad)' : v >= 0.6 ? 'var(--level-warn)' : 'var(--level-ok)')

function Frustration({ history }: { history: MonitorSnapshot['frustration'] }) {
  const { value, escalated } = history.at(-1) ?? { value: 0, escalated: false }
  return (
    <Panel
      title="Frustration"
      note={`${mood(value)} · ${Math.round(value * 100)}%${escalated ? ' · handed to a person' : ''}`}
    >
      <div
        role="meter"
        aria-label="Frustration"
        aria-valuemin={0}
        aria-valuemax={1}
        aria-valuenow={value}
        className="bg-muted relative mt-2 h-2 rounded-full"
      >
        <div className="h-full rounded-full bg-(--c)" style={{ ...color(moodColor(value)), width: `${value * 100}%` }} />
        <div title="Two turns above this hand off" className="bg-foreground/50 absolute top-0 left-[60%] h-2 w-px" />
        <div title="One turn above this hands off" className="bg-foreground absolute top-0 left-[80%] h-2 w-px" />
      </div>
      <div aria-hidden="true" className="mt-2 flex h-6 items-end gap-1">
        {history.map((h, i) => (
          <span
            key={i}
            className="max-w-4 flex-1 rounded-t-xs bg-(--c)"
            style={{ ...color(moodColor(h.value)), height: `${Math.max(8, h.value * 100)}%` }}
          />
        ))}
      </div>
    </Panel>
  )
}

function Tracking({ monitor: { tracked } }: { monitor: MonitorSnapshot }) {
  return (
    <Panel title="Tracking">
      {tracked.length ? null : <Empty>Orders, rides and tickets show here once they exist.</Empty>}
      {[...tracked].reverse().map((t) => (
        <div key={t.id} style={color(ENDPOINTS[t.kind].color)} className="mt-2 text-xs">
          <p className="flex justify-between gap-2">
            <span className="min-w-0 break-words">{t.title}</span>
            <span className="shrink-0 font-medium">{t.id}</span>
          </p>
          <div className="mt-1 flex gap-1">
            {t.stages.map((s) => (
              <span
                key={s.name}
                title={s.label}
                className={cn('bg-muted h-1.5 flex-1 rounded-full', t.progress >= s.at && 'bg-(--c)')}
              />
            ))}
          </div>
          <p className="text-muted-foreground mt-1 flex justify-between">
            {t.label}
            <span>{t.done ? 'done' : `about ${t.minutes_left} min left`}</span>
          </p>
        </div>
      ))}
    </Panel>
  )
}

// ---- developer controls ----

function download(call: Call) {
  const saved = call.savedSession()
  const url = URL.createObjectURL(new Blob([JSON.stringify(saved)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `session-${saved.session_id.slice(0, 8)}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function readSession(file: File) {
  const saved = JSON.parse(await file.text()) as SavedSession
  if (!Array.isArray(saved.turns) || !saved.turns.length || !saved.turns.every((t) => Array.isArray(t.events))) {
    throw new Error('Not a saved session')
  }
  return saved
}

function Controls({ call, agent, onSent }: { call: Call; agent: CallSnapshot; onSent?: () => void }) {
  const file = useRef<HTMLInputElement>(null)
  const [badFile, setBadFile] = useState(false)
  const small = buttonVariants({ variant: 'outline', size: 'sm' })
  return (
    <Panel title="Try it">
      <ul className="mt-2 flex flex-col gap-1.5">
        {SAMPLES.map((text) => (
          <li key={text}>
            <button
              type="button"
              disabled={agent.busy}
              onClick={() => {
                call.sendText(text)
                onSent?.()
              }}
              className="chatcn-focus hover:bg-muted w-full rounded-lg border px-2.5 py-1.5 text-left text-xs disabled:opacity-50"
            >
              {text}
            </button>
          </li>
        ))}
      </ul>
      <label className="mt-3 flex items-center gap-2 text-xs">
        <input
          type="checkbox"
          role="switch"
          className="accent-foreground size-4"
          checked={agent.speakTyped}
          onChange={(e) => call.setSpeakTyped(e.target.checked)}
        />
        Speak replies to typed messages and taps
      </label>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={small} disabled={!agent.canSave} onClick={() => download(call)}>
          <DownloadIcon aria-hidden="true" />
          Save session
        </button>
        <button type="button" className={small} onClick={() => file.current?.click()}>
          <PlayIcon aria-hidden="true" />
          Replay a file
        </button>
        <a href="/agent" target="_blank" rel="noreferrer" className={small}>
          <ExternalLinkIcon aria-hidden="true" />
          Agent desk
        </a>
      </div>
      <input
        ref={file}
        type="file"
        accept=".json,application/json"
        hidden
        onChange={async (e) => {
          const chosen = e.target.files?.[0]
          e.target.value = '' // so the same file can be picked again
          if (!chosen) return
          try {
            const saved = await readSession(chosen)
            setBadFile(false)
            onSent?.()
            void call.replay(saved, chosen.name)
          } catch {
            setBadFile(true)
          }
        }}
      />
      {badFile ? (
        <p role="alert" className="mt-2 text-xs text-(--level-bad)">
          That file is not a saved session.
        </p>
      ) : null}
    </Panel>
  )
}
