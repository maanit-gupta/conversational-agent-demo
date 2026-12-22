# Events the live display reads

Events reach the page over `GET /events` (SSE, one JSON object per message). They may also be in the
`events` list of a `/api/turn` reply; the page drops repeats by `id`.

Every event has `id` (unique), `ts` (unix seconds) and `session_id`.

| Event | Fields |
|---|---|
| Endpoint fire (no `type`) | `endpoint`, `status` (`ok` or `error`), `latency_ms`, `request`, `response`, `source` |
| `type: "slots"`, once per turn | `intent`, `confidence` (0 to 1), `slots` (object, null = not filled), `missing_slots` (names), `action` (`ask_followup`, `confirm`, `fire_endpoint`, `handoff`, `chat` or `track`), `reason`, `stage` (see below; null when no cab or food task is open) |
| `type: "timings"`, once per turn | `stt_ms`, `groq_ms`, `chat_ms`, `tts_ms`, `total_ms`; null = the stage did not run |
| `type: "credits"` | `session_inr`, `total_inr` |
| `type: "budget_stop"` | `total_inr`, `limit_inr`. When it stops the speech-to-text of `/api/voice`, the response is `heard_nothing: true` with only this event: the customer must type instead |
| `type: "language"`, once per turn | `code` (`en-IN`, `hi-IN`, `hinglish`, `ta-IN`, …), `name` |
| `type: "decision"`, once per turn | `source` (`groq`, `stub`, or `tap` for a button), `ms`, `json` (Groq's validated action JSON, null for the stub), `final_action`, `final_reason` (after the server's rules) |
| `type: "frustration"`, once per turn | `value` (0 to 1), `escalated` (true when it caused the handoff) |
| `type: "tracking"` | `item_id`, `kind` (endpoint), `title`, `stage`, `label`, `stages` (`name`, `label`, `at`), `progress` (0 to 1), `minutes_left`, `done` |
| `type: "agent_message"` | `message`: `id`, `ts`, `from` (`agent`), `text` |
| `type: "desk"` | `action` (`opened`, `message`, `closed`), plus `case` or `message` |

`slots` and `timings` are shown only on the page whose session they name. `credits` totals and
`budget_stop` are shown on every page.

**Handoff.** An `ok` fire of `human_handoff` for this session opens the "Human agent joined" card. It
reads `agent`, `handoff_id`, `queue_position`, `wait_minutes` and `summary` (text, one line per point) from `response`. "Resume bot"
("Back to the assistant") sends `POST /api/resume` with `{"session_id", "state"}` and gets a new `view` and `state` back; any 2xx closes the card. While paused, `/api/turn` returns
`reply: null, paused: true, events: []`.

**Talk button** (`/classic`). The page owns its state: `setTalk("idle" | "listening" | "recording" | "thinking" | "speaking")`.
Hold it (or the space bar) to record; release to send. In hands-free mode it shows `listening` and is disabled.

**Turn responses.** `/api/turn`, `/api/voice` and `/api/action` return every event of the turn in `events` and the
endpoint fires alone in `fires`, plus `reply`, `language`, `transcript`, `audio` (base64 WAV or null), `paused`,
`view` and `state` (both below). On Vercel `/api/config` says `stream: false` and the page uses these instead of
`/events`.

**Quote, then confirm.** A cab or food request is never booked the moment its slots are full. The server reads the
priced quote back (`action: "confirm"`, `stage: "confirming"`) and the endpoint fires only after an explicit yes: the
customer says it (Groq reports `user_move: "accept"`) or taps Confirm (`/api/action`). The booked price is the quoted
price. Complaints and handoffs fire as soon as they are complete. `stage` is one of `collecting` (asking one
question), `quoting` (choosing among priced options), `offering` (one offer on the table), `confirming` (waiting for a
yes) or `booked`.

**Cab flow.** pickup → drop → passengers and bags → now or later → budget → all types quoted (`options`; one that can't
take the people or bags has `action: null`) → one upgrade offer → confirm. Known or skipped questions are not asked.
"Too expensive" offers the next cheaper type that fits, or says this is the lowest fare. A booked ride can be cancelled
while tracking is `driver_assigned`, `driver_arriving` or `arrived` (stage then `cancelled`); changing it cancels and
quotes again.

**Food flow.** dish (or "what's good?": up to 3 dishes that fit the diet, allergies and budget, popular first) →
restaurant (`quoting`, both prices, when a dish is at more than one) or address → veg or non-veg and allergies → spice
(spicy dishes only) → budget, delivery included → one add-on from the same restaurant (`offering`) → delivery note and
cash or UPI → confirm. Quantity is 1 unless said. Known or skipped questions are not asked. A dish that lists a named
allergen, or isn't veg for a veg customer, is asked about (`ask.key: "allergy"`; tap `skip` `allergy` to keep it or
`remove_item` to drop it). While an allergy is noted, the server ends every food reply by saying the kitchen can't
guarantee it. "Too expensive" offers to drop the add-on, then a cheaper dish of the same kind, or says this is the
lowest price. A yes that also changes the payment, note or quantity is read back again, not booked. An order can be
cancelled while tracking is `confirmed` or `preparing`.

**`view`.** What the screen draws, rebuilt on every response:

```
{ task: "cab_booking" | "food_ordering" | null,
  stage: "collecting" | "quoting" | "offering" | "confirming" | "booked" | null,
  ask:   {key, text} | null,                  // the one question being asked
  chips: [{label, action: {type, value}}],
  options: [{id, title, subtitle, price_inr, over_budget, recommended, action}],   // cab types, restaurants or dishes
  offer: {id, title, price_inr, accept, decline} | null,                             // while offering
  cart:  {lines: [{id, name, qty, price_inr}], fee_inr, total_inr} | null,           // price_inr is per unit
  ride:  {pickup, drop, time, vehicle, fare_inr, passengers, luggage} | null,
  prefs: {budget_inr, diet, spice, allergies, passengers, luggage, payment, note},
  booked: [{id, kind, title, total_inr, can_cancel}] }
```

**`state`.** A compressed, HMAC-signed snapshot of the session (its fields, the paused flag, the tracked orders and
rides, a revision number), signed with `SESSION_SECRET`. Keep the latest one and send it back as `state` on the next
`/api/turn`, `/api/voice` (form field) or `/api/action`. A server with no memory of the session loads it and carries
on with the same order. A bad signature, another session's state or an oversized one is ignored. If the server's own
copy has a newer revision (for example the agent desk handed the customer back), the server's copy wins.

**`POST /api/action`.** `{session_id, type, value, state}`: a button tap. Server rules only, never Groq; the response
has the same shape as a turn. `type` is one of `choose` (`value`: the option's `action.value`, such as `sedan`, `Punjabi Tadka` or `pav-bhaji@chaat-junction`; a place
name while pickup or drop is asked; or `cab_booking` / `food_ordering` to start that task), `set_pref`
(`{key, value}`), `skip` (a question key), `accept_offer`, `decline_offer`, `set_qty` (`{id, qty}`), `remove_item`
(a line `id`), `confirm` (book the quote) or `cancel` (no value: drop the quote; an order or ride ID: cancel that booking).

**Tracking.** `GET /api/track?session_id=` returns `items`: the `tracking` fields with `id` and `can_cancel`. The page polls it
while a booking is under way, to keep the receipts current.

**Preview without a backend.** On the old page, `/classic?mock` plays the SPEC demo script from scripted events and
`/classic?mock=budget` shows the ₹900 stop. The Play demo button (`replays/guided.json`) and `/?replay=demo` replay recorded live voice sessions, audio included,
with no API calls; "Save session" downloads the current one and "Replay…" plays a saved file.
