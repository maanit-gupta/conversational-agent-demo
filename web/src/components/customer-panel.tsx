// What the customer sees below the captions: where the booking stands, what can be picked, the
// offer, the cart or ride, receipts, and the person who took over. Drawn from `view`; every
// button is a server action (docs/events.md), so none of it needs the voice or Groq.

import { type ReactNode, useEffect, useRef, useState } from 'react'
import { CarIcon, CheckIcon, HeadsetIcon, MinusIcon, PlayIcon, PlusIcon, SquareIcon, Trash2Icon, UtensilsIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { CabMap } from '@/components/cab-map'
import type { View, ViewAction } from '@/lib/api'
import type { CallSnapshot } from '@/lib/call'
import { plural, rupees } from '@/lib/format'
import type { MonitorSnapshot } from '@/lib/monitor'
import { cn } from '@/lib/utils'

type Tap = (action: ViewAction, label: string) => void

const MAX_QTY = 20 // app/actions.py

const START: { label: string; Icon: typeof CarIcon; action: ViewAction }[] = [
  { label: 'Book a cab', Icon: CarIcon, action: { type: 'choose', value: 'cab_booking' } },
  { label: 'Order food', Icon: UtensilsIcon, action: { type: 'choose', value: 'food_ordering' } },
]

const isOpen = (view: View | null) => Boolean(view?.task && view.stage && view.stage !== 'booked')

/** Whether the panel has more than the opening buttons, so the orb should make room. */
export function panelIsBusy({ segments, notice, replay }: CallSnapshot) {
  return segments.length > 0 || notice !== null || replay !== null
}

export function CustomerPanel({
  agent,
  monitor,
  onTap,
  onResume,
  onPlayDemo,
  onStopReplay,
}: {
  agent: CallSnapshot
  monitor: MonitorSnapshot
  onTap: Tap
  onResume: () => void
  onPlayDemo: () => void
  onStopReplay: () => void
}) {
  const { view, notice, paused, replay, canTap, loadingReplay } = agent
  const top = useRef<HTMLDivElement>(null)
  const tapped = useRef(false)

  // New content starts at the top. The button that was tapped may be gone, so keep the keyboard here.
  useEffect(() => {
    const region = top.current?.closest<HTMLElement>('[data-slot="voice-session-panel"]')
    region?.scrollTo({ top: 0 })
    if (tapped.current && document.activeElement === document.body) region?.focus({ preventScroll: true })
    tapped.current = false
  }, [view])

  const tap: Tap = (action, label) => {
    tapped.current = true
    onTap(action, label)
  }

  const open = isOpen(view)
  const fresh = agent.segments.length === 0 && !agent.inCall
  const booked = [...(view?.booked ?? [])].reverse()
  return (
    <div
      ref={top}
      className={cn(
        'mx-auto flex w-full max-w-3xl flex-col gap-3 text-sm',
        // Buttons in a recording can't be used, but they are part of what it shows.
        replay && '[&_button:disabled:not([data-unavailable])]:opacity-100',
      )}
    >
      {notice ? (
        <p role="status" className="text-pretty">
          {notice}
        </p>
      ) : null}
      {replay ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p>
            <span className="font-medium">This is a recording.</span>{' '}
            <span className="text-muted-foreground">
              {replay.done ? 'It has finished. Nothing was booked.' : `Nothing is being booked. Part ${replay.turn} of ${replay.total}.`}
            </span>
          </p>
          <div className="flex gap-2">
            {replay.done && replay.name === 'guided' ? (
              <Button size="lg" disabled={loadingReplay} onClick={onPlayDemo}>
                <PlayIcon aria-hidden="true" />
                Play again
              </Button>
            ) : null}
            <Button variant="outline" size="lg" onClick={onStopReplay}>
              {replay.done ? null : <SquareIcon aria-hidden="true" />}
              {replay.done ? 'Close' : 'Stop'}
            </Button>
          </div>
        </div>
      ) : null}
      {paused ? <HandoffCard agent={agent} onResume={onResume} /> : null}
      {open ? <Task view={view!} disabled={!canTap} onTap={tap} /> : null}
      {booked.map((b) => (
        <Receipt key={b.id} booking={b} monitor={monitor} disabled={!canTap} onTap={tap} />
      ))}
      {open || paused || replay ? null : (
        <div className="flex flex-wrap justify-center gap-2">
          {START.map(({ label, Icon, action }) => (
            <Button key={label} variant="outline" size="lg" disabled={!canTap || loadingReplay} onClick={() => tap(action, label)}>
              <Icon aria-hidden="true" />
              {label}
            </Button>
          ))}
          {fresh ? (
            <>
              <Button variant="outline" size="lg" disabled={loadingReplay} onClick={onPlayDemo}>
                <PlayIcon aria-hidden="true" />
                {loadingReplay ? 'Opening the demo…' : 'Play demo'}
              </Button>
              <p className="text-muted-foreground w-full text-center text-xs">
                The demo is a recording with sound. It needs no microphone and books nothing.
              </p>
            </>
          ) : null}
        </div>
      )}
    </div>
  )
}

function Card({ className, ...props }: React.ComponentProps<'section'>) {
  return <section className={cn('bg-background rounded-xl border p-3', className)} {...props} />
}

// ---- the open booking ----

const STEPS = { cab_booking: ['Trip', 'Cab', 'Confirm'], food_ordering: ['Dish', 'Extras', 'Confirm'] }

function stepOf({ task, stage, cart }: View) {
  if (stage === 'confirming') return 2
  if (stage === 'offering') return 1
  if (task === 'cab_booking') return stage === 'quoting' ? 1 : 0
  return stage === 'collecting' && cart ? 1 : 0 // the dish is settled once there is a cart
}

function Task({ view, disabled, onTap }: { view: View; disabled: boolean; onTap: Tap }) {
  const { stage, chips, options, offer, cart, ride, route, ask } = view
  const isCab = view.task === 'cab_booking'
  const showMap = isCab && stage !== 'booked'
  const mapPickup = ride?.pickup ?? route?.pickup ?? null
  const mapDrop = ride?.drop ?? route?.drop ?? null
  const mapPickOptions =
    isCab && (ask?.key === 'pickup' || ask?.key === 'drop')
      ? chips.map(({ label, action }) => ({ label, onPick: () => onTap(action, label) }))
      : undefined
  const answers = chips.map(({ label, action }, i) => {
    const main = i === 0 && (stage === 'offering' || stage === 'confirming')
    return (
      <Button
        key={label}
        variant={main ? 'default' : 'outline'}
        size="lg"
        disabled={disabled}
        onClick={() => onTap(action, label)}
      >
        {label}
      </Button>
    )
  })
  const buttons = answers.length ? <div className="flex flex-wrap gap-2">{answers}</div> : null
  return (
    <>
      <div className="flex items-center justify-between gap-2">
        <Steps labels={STEPS[view.task!]} current={stepOf(view)} />
        {stage === 'confirming' ? null : (
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            disabled={disabled}
            onClick={() => onTap({ type: 'cancel' }, 'Cancel')}
          >
            Cancel
          </Button>
        )}
      </div>
      {showMap ? (
        <CabMap pickup={mapPickup} drop={mapDrop} pickOptions={mapPickOptions} disabled={disabled} />
      ) : null}
      {offer ? (
        <Card aria-label="Offer" className="border-(--brand) flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="font-medium">{offer.title}</p>
            {view.task === 'cab_booking' ? (
              <p className="text-muted-foreground">New fare {rupees(offer.price_inr)}</p>
            ) : null}
          </div>
          {buttons}
        </Card>
      ) : null}
      {options.length ? <Options options={options} disabled={disabled} onTap={onTap} /> : null}
      {offer || stage === 'confirming' ? null : buttons}
      {ride ? (
        <Ride ride={ride} prefs={view.prefs}>
          {buttons}
        </Ride>
      ) : null}
      {cart ? (
        <Cart cart={cart} prefs={view.prefs} disabled={disabled} onTap={onTap}>
          {stage === 'confirming' ? buttons : null}
        </Cart>
      ) : null}
    </>
  )
}

function Steps({ labels, current }: { labels: string[]; current: number }) {
  return (
    <ol aria-label="Progress" className="flex min-w-0 flex-1 items-center gap-2">
      {labels.map((label, i) => (
        <li
          key={label}
          aria-current={i === current ? 'step' : undefined}
          className={cn(
            'flex items-center gap-1.5 not-last:after:bg-border not-last:after:h-px not-last:after:w-3 not-last:after:content-[""] sm:not-last:after:w-6',
            i === current ? 'font-medium' : 'text-muted-foreground',
          )}
        >
          <span
            className={cn(
              'grid size-5 place-items-center rounded-full border text-xs tabular-nums',
              i === current && 'bg-primary text-primary-foreground border-transparent',
            )}
          >
            {i < current ? <CheckIcon aria-label="Done" className="size-3" /> : i + 1}
          </span>
          {label}
        </li>
      ))}
    </ol>
  )
}

function Options({ options, disabled, onTap }: { options: View['options']; disabled: boolean; onTap: Tap }) {
  return (
    <ul className="grid grid-cols-[repeat(auto-fit,minmax(9.5rem,1fr))] gap-2">
      {options.map((o) => (
        <li key={o.id} className="flex">
          <button
            type="button"
            disabled={disabled || !o.action}
            data-unavailable={o.action ? undefined : ''}
            onClick={() => o.action && onTap(o.action, o.title)}
            className={cn(
              'chatcn-focus bg-background hover:bg-muted flex w-full flex-col items-start gap-0.5 rounded-xl border p-2.5 text-left disabled:pointer-events-none',
              o.action ? disabled && 'opacity-60' : 'opacity-50',
              o.recommended && 'border-(--brand)',
            )}
          >
            <span className="font-medium">{o.title}</span>
            <span className="text-muted-foreground text-xs">{o.subtitle}</span>
            <span className="mt-auto flex w-full flex-wrap items-center gap-x-2 pt-1">
              <span className="font-medium tabular-nums">{rupees(o.price_inr)}</span>
              {o.recommended ? <span className="text-xs font-medium text-(--brand)">Suggested</span> : null}
              {o.over_budget ? <span className="text-xs text-(--level-warn)">Over budget</span> : null}
            </span>
          </button>
        </li>
      ))}
    </ul>
  )
}

/** How it will be paid, and anything the customer asked for. */
function details({ payment, spice, note, allergies }: View['prefs'], food: boolean) {
  return [
    payment && `Pay by ${payment === 'upi' ? 'UPI' : 'cash'}`,
    food && spice && `Spice: ${spice}`,
    food && allergies?.length ? `Allergies noted: ${allergies.join(', ')}` : null,
    note && `Note: ${note}`,
  ]
    .filter(Boolean)
    .join(' · ')
}

function Total({ label, amount }: { label: string; amount: number }) {
  return (
    <p className="flex justify-between border-t pt-2 font-medium">
      {label}
      <span className="tabular-nums">{rupees(amount)}</span>
    </p>
  )
}

function Ride({ ride, prefs, children }: { ride: NonNullable<View['ride']>; prefs: View['prefs']; children: ReactNode }) {
  const about = [
    ride.time.toLowerCase() === 'now' ? 'Now' : ride.time,
    ride.vehicle === 'suv' ? 'SUV' : ride.vehicle[0].toUpperCase() + ride.vehicle.slice(1),
    ride.passengers !== null && plural(ride.passengers, 'person').replace('persons', 'people'),
    ride.luggage !== null && plural(ride.luggage, 'bag'),
    details(prefs, false),
  ]
  return (
    <Card aria-label="Your ride" className="flex flex-col gap-2">
      <p className="font-medium">
        {ride.pickup} → {ride.drop}
      </p>
      <p className="text-muted-foreground">{about.filter(Boolean).join(' · ')}</p>
      <Total label="Fare" amount={ride.fare_inr} />
      {children}
    </Card>
  )
}

function Cart({
  cart,
  prefs,
  disabled,
  onTap,
  children,
}: {
  cart: NonNullable<View['cart']>
  prefs: View['prefs']
  disabled: boolean
  onTap: Tap
  children: ReactNode
}) {
  const about = details(prefs, true)
  return (
    <Card aria-label="Your order" className="flex flex-col gap-2">
      <ul className="flex flex-col gap-1">
        {cart.lines.map(({ id, name, qty, price_inr }) => {
          const set = (n: number) => onTap({ type: 'set_qty', value: { id, qty: n } }, `${n} × ${name}`)
          const remove = () => onTap({ type: 'remove_item', value: id }, `Remove ${name}`)
          return (
            <li key={id} className="flex items-center gap-2">
              <span className="min-w-0 flex-1">{name}</span>
              <span className="flex items-center">
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={qty > 1 ? `One less ${name}` : `Remove ${name}`}
                  disabled={disabled}
                  onClick={() => (qty > 1 ? set(qty - 1) : remove())}
                >
                  {qty > 1 ? <MinusIcon /> : <Trash2Icon />}
                </Button>
                <span className="w-5 text-center tabular-nums">{qty}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`One more ${name}`}
                  disabled={disabled || qty >= MAX_QTY}
                  onClick={() => set(qty + 1)}
                >
                  <PlusIcon />
                </Button>
              </span>
              <span className="w-16 text-right tabular-nums">{rupees(qty * price_inr)}</span>
            </li>
          )
        })}
      </ul>
      <p className="text-muted-foreground flex justify-between">
        Delivery
        <span className="tabular-nums">{rupees(cart.fee_inr)}</span>
      </p>
      <Total label="Total" amount={cart.total_inr} />
      {about ? <p className="text-muted-foreground">{about}</p> : null}
      {children}
    </Card>
  )
}

// ---- after booking ----

const ON_THE_WAY = ['driver_assigned', 'driver_arriving'] // the driver's ETA still means something

function Receipt({
  booking,
  monitor,
  disabled,
  onTap,
}: {
  booking: View['booked'][number]
  monitor: MonitorSnapshot
  disabled: boolean
  onTap: Tap
}) {
  const [asking, setAsking] = useState(false)
  const status = monitor.tracked.find((t) => t.id === booking.id)
  const answer = monitor.bookings[booking.id]
  const cab = booking.kind === 'cab_booking'
  const noun = cab ? 'ride' : 'order'
  const later = answer?.status === 'scheduled'

  let eta: string | null = null
  if (cab && later) eta = `Pickup at ${answer.time}`
  else if (cab && answer && (!status || ON_THE_WAY.includes(status.stage))) {
    eta = `Driver in about ${answer.eta_minutes} min`
  } else if (!cab && status && !status.done) eta = `About ${status.minutes_left} min to go`

  const about = [!later && status?.label, eta, cab && answer?.vehicle].filter(Boolean)
  return (
    <Card aria-label={`Receipt for ${noun} ${booking.id}`} className="flex flex-col gap-2">
      <div className="flex items-start justify-between gap-3">
        <p className="flex items-center gap-1.5 font-medium">
          <CheckIcon aria-hidden="true" className="size-4 text-(--level-ok)" />
          {cab ? 'Ride booked' : 'Order placed'}
        </p>
        <span className="text-muted-foreground tabular-nums">{booking.id}</span>
      </div>
      <p>{booking.title}</p>
      {cab && typeof answer?.pickup === 'string' && typeof answer?.drop === 'string' ? (
        <CabMap
          pickup={answer.pickup}
          drop={answer.drop}
          trackingStage={status?.stage ?? (typeof answer.status === 'string' ? answer.status : null)}
          etaLabel={eta}
          className="h-40 sm:h-44"
        />
      ) : null}
      {about.length ? <p className="text-muted-foreground">{about.join(' · ')}</p> : null}
      {booking.total_inr === null ? null : <Total label={cab ? 'Fare' : 'Total'} amount={booking.total_inr} />}
      {(status?.can_cancel ?? booking.can_cancel) ? (
        <div className="flex flex-wrap gap-2">
          {asking ? (
            <>
              <Button
                variant="destructive"
                size="lg"
                autoFocus
                disabled={disabled}
                onClick={() => {
                  setAsking(false)
                  onTap({ type: 'cancel', value: booking.id }, `Cancel ${noun} ${booking.id}`)
                }}
              >
                Yes, cancel it
              </Button>
              <Button variant="outline" size="lg" onClick={() => setAsking(false)}>
                Keep it
              </Button>
            </>
          ) : (
            <Button variant="outline" size="lg" disabled={disabled} onClick={() => setAsking(true)}>
              Cancel {noun}
            </Button>
          )}
        </div>
      ) : null}
    </Card>
  )
}

// ---- a person takes over ----

function HandoffCard({ agent: { handoff, resuming, replay }, onResume }: { agent: CallSnapshot; onResume: () => void }) {
  const about = [
    handoff?.handoff_id,
    handoff?.queue_position !== undefined && `Number ${handoff.queue_position} in the queue`,
    handoff?.wait_minutes !== undefined && `about ${handoff.wait_minutes} min wait`,
  ].filter(Boolean)
  return (
    <Card role="status" aria-label="Human agent" className="flex flex-col gap-2 border-(--ep-human)">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-1.5 font-medium">
          <HeadsetIcon aria-hidden="true" className="size-4 text-(--ep-human)" />
          {handoff?.agent ? `${handoff.agent} is taking over` : 'A person is taking over'}
        </p>
        {replay ? null : (
          <Button variant="outline" size="lg" disabled={resuming} onClick={onResume}>
            Back to the assistant
          </Button>
        )}
      </div>
      {about.length ? <p className="text-muted-foreground">{about.join(' · ')}</p> : null}
      {handoff?.summary ? <p className="whitespace-pre-line">{handoff.summary}</p> : null}
    </Card>
  )
}
