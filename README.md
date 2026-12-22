# Voice agent with a live endpoint display (Groq + Sarvam)

Talk to it in the browser in English, Hindi, Hinglish or eight other Indian languages. Each turn,
Groq decides what to do, Sarvam talks back, and the page shows the backend endpoints lighting up
as they fire: **food ordering**, **cab booking**, **conflict resolution** and **human handoff**.

```
mic ─► Sarvam STT (saaras:v4) ─► Groq decides (gpt-oss-120b, strict JSON) ─► follow-up, or fire endpoint(s)
                                                                              │
browser ◄─ audio + text + events ◄─ Sarvam TTS (bulbul:v4-flash) ◄─ Sarvam reply (sarvam-105b-conversations)
```

Groq only extracts what was said. The server's own rules decide what to ask, quote and offer, and nothing is booked
before an explicit yes. Sarvam does all the talking, from facts the server gives it.

## How a conversation goes

1. **Questions**, one a turn, skipping anything already said. Cab: pickup, drop, people and bags, now or later, budget.
   Food: dish (or "what's good?"), restaurant or address, diet and allergies, spice, budget.
2. **Quote**: real options and prices from `fixtures/`, with the ones over budget marked.
3. **One offer**: a cab upgrade, or a drink, side or dessert. A "no" ends it. "Too expensive" gets a cheaper
   option, or a plain "this is the lowest price". Discounts are never invented.
4. **Confirm**: the total and payment (cash or UPI, both pretend) are read back. Only a yes fires the endpoint.
5. **After booking**: cancel while the driver hasn't started the trip, or while the food is still being prepared.

Allergies filter the menu, but the agent never says a dish is safe. The rules are in `app/selling.py` and
`app/dialogue.py`.

## What's on the page

- **Chat** with push-to-talk (hold the button or the space bar), a text box, and a language badge on every turn.
- **Hands-free mode**: just talk. Speech is detected in the browser; speak over the bot to interrupt it (barge-in).
- **One call window** holds everything the customer sees: captions, steps, option cards, the offer, the cart or ride,
  receipts and the handoff card. A cab or a food order can be done by taps alone, without using Groq.
- **Internals** sit beside it (a drawer on small screens). The presentation button, or `/?present`, hides them.
  They hold everything below. The earlier single-file page is at `/classic`.
- **Endpoint cards** that flash when they fire, and a log of every request and response.
- **Slots**: the current intent and slots, missing ones highlighted.
- **Stage timings** per turn: STT, Groq, Sarvam chat, TTS.
- **Credit meter**: ₹ spent this session and in total, out of ₹1,000, with the ₹900 hard stop marked.
- **Decision explainer**: Groq's JSON for the turn and the server's final action.
- **Frustration meter**: rising anger hands off to a person automatically.
- **Tracking**: orders, rides and tickets move through their stages; ask "where's my food?".
- **Multi-intent turns**: "order biryani and book a cab home" quotes and confirms one after the other.
- **Human handoff**: a "Human agent joined" card with a 3-line summary; the bot pauses.
- **Agent desk** at `/agent`: a second tab where a person reads the case and replies into the customer's chat
  live, then hands back to the bot.
- **Save and replay**: download a session and replay it, audio included, without spending credits.
  `/?replay=demo` plays a recorded run of an earlier demo script.
- **Play demo**, on the opening screen: a recorded cab ride, food order and handoff, with sound. It is labelled as a
  recording and needs no keys, microphone or credits, so it is the safe thing to show in a meeting.

## Setup

Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then add GROQ_API_KEY and SARVAM_API_KEY
uvicorn app.server:app --reload
```

Open http://127.0.0.1:8000. The microphone needs `localhost`/`127.0.0.1` or HTTPS.

### The page (`web/`)

The built page is committed in `static/app/`, so running or deploying the app needs no Node. To change it:

```bash
cd web && npm install
npm run dev      # http://localhost:5173/app/, passing /api and /events to the server on port 8000
npm run build    # type-checks and writes static/app/; run it after every change and keep the result
```

### `.env`

| Variable | Meaning |
|---|---|
| `GROQ_API_KEY` | Groq decides each turn. Without it, keyword rules pick the endpoint. |
| `SARVAM_API_KEY` | Sarvam STT, replies and TTS. |
| `OFFLINE` | `1` (or no Sarvam key) means no Sarvam calls at all. |
| `SESSION_SECRET` | Signs the conversation state the browser carries. Any long random string, such as `openssl rand -hex 32`. Unset, each process makes its own: fine on a laptop, but on Vercel a conversation would be lost when the instance changes. |
| `SESSION_LIMIT_INR` | Most one browser session may spend (default ₹25). |
| `SPENT_BEFORE_INR` | Earlier spend to count toward the ₹900 stop when the ledger is new. |
| `BLOB_READ_WRITE_TOKEN` | Set by Vercel when a Blob store is connected; the ledger lives there. |

Keys stay in `.env` (gitignored) locally and in Vercel environment variables when deployed. They are never logged.

## Offline vs live

- **Offline** (`OFFLINE=1`): Groq still decides; replies are templates (English, Hindi or Hinglish); no audio; a recording stands for
  "Book a cab to the airport". Costs nothing. All tests run this way.
- **Live** (`OFFLINE=0` and a Sarvam key): real STT, Sarvam-written replies in the user's language, spoken replies.

## Budget

Sarvam credits are roughly ₹1 each; there are about ₹1,000. Every Sarvam call is estimated from its size at the
published prices (`app/budget.py`) and recorded in a ledger (`data/credits.json` locally, a Vercel Blob when deployed) that survives
restarts. At **₹900 total** every Sarvam call is refused, the page shows a banner, and the agent carries on in text
with template replies. One session is also capped at ₹25. A voice turn costs about ₹0.45, mostly TTS.

Groq is on the free tier: about 100 requests a day on `openai/gpt-oss-120b`. When it refuses or fails, the decider
retries once on `openai/gpt-oss-20b`, then hands off to a person.

## Brand

The name, logo text, mark and accent colour (light and dark) are in `web/src/brand.ts`. Change them there and run
`npm run build` in `web/`; the page title, tab icon, logo, buttons, orb and focus rings follow. Keep accents at 4.5:1 contrast.

## Recording the guided demo

```bash
OFFLINE=0 python scripts/record_guided.py     # about 10 minutes, 15 Groq calls, ₹6.50 of Sarvam credits; needs ffmpeg
```

It speaks the customer's lines with a Sarvam voice, runs them through the real pipeline and writes
`static/replays/guided.json`. If a turn goes another way it stops, and running it again goes on from the last good
turn. `--lang hinglish --out data/voice_hinglish.json` runs the same conversation in Hinglish as a check. `--model` uses another Groq model when the main one has reached its daily limit.

## Tests and eval

```bash
pytest                                   # Groq and Sarvam mocked, no network
python scripts/eval_routing.py --only --gap 13   # 44 routing phrases on the main Groq model (about 50 calls)
OFFLINE=0 python scripts/check_languages.py --model openai/gpt-oss-20b --gap 12   # books a cab in every language
python scripts/eval_routing.py --cases tests/addon_cases.jsonl   # multi-intent, tracking, anger, more languages
```

The two live checks can run at the same time when each has its own Groq model, because the limits are per model.
The language check spends about ₹0.05 a language and appends every reply to `docs/eval/languages_<date>.md`.
The eval report goes to `logs/eval_<date>.txt`.
Latest: 44/44 on `gpt-oss-120b`, including 6/6 requests for a human.

## Demo steps

For a meeting, **Play demo** on the opening screen is the safe choice: it needs no keys, credits or microphone.

Live, press **Start call** and say (or tap the cards):

1. "I need a cab from Indiranagar to the airport. We're two people with one bag." → "Right now" → "My budget is one
   thousand rupees" → the cab types appear with fares.
2. "I'll take the mini" → an upgrade offer → "No, thanks" → "That's too expensive" → a cheaper cab → "Yes" →
   "Yes, book it" → **Cab booking** fires.
3. "What's good for a vegetarian? I'm allergic to nuts." → "Pav bhaji from Chaat Junction" → "Medium spicy, budget three
   hundred" → an add-on → "Yes" → "UPI, no note" → "Yes, place the order" → **Food ordering** fires.
4. "My last order came cold and the driver was rude" → **Conflict resolution** fires.
5. "I'd like to talk to a real person" → **Human handoff** fires and the bot pauses. Open `/agent` in another tab to
   reply as the agent. Show this step from a laptop, not the Vercel link (see below).

The conversation uses about 15 of Groq's 100 free requests a day for each model; taps use none. The Hinglish lines are in
`scripts/record_guided.py`. An older recorded run is `/?replay=demo`.

## Logs

Each session writes `logs/<session_id>.jsonl`: transcript, language, Groq's action JSON, endpoint requests and
responses, the reply and where it came from, stage timings and cost. `GET /api/session/<id>/log` returns it.
On Vercel logs go to `/tmp` and last only as long as the function instance.

## Deploying to Vercel

The repo deploys as a FastAPI app with zero config (`app/server.py`). Set `GROQ_API_KEY`, `SARVAM_API_KEY`, `OFFLINE=0` and `SESSION_SECRET` for each environment you deploy
(Preview and Production have separate values), and connect a Blob store so the credit ledger persists. Run `npm run build` in `web/` first.

```bash
vercel link
vercel deploy          # a preview
```

`.vercelignore` replaces `.gitignore` for these uploads, so anything private must be listed in both.

A conversation survives a change of server instance, because the browser carries its signed state. **The agent desk's
list of cases is still in memory**, so on Vercel `/agent` may not show a customer who is waiting: show the human
takeover from a laptop. The page polls instead of streaming.

## Layout

```
app/        server.py (routes), pipeline.py (a turn), decider.py (Groq), dialogue.py (slot and handoff rules),
            selling.py (questions, quotes, offers), actions.py (button taps), state.py (signed session state),
            sarvam.py (STT, chat, TTS), budget.py (ledger), lang.py, phrases.py (Hindi and Hinglish fallback text), tracking.py, desk.py, sessionlog.py, services/
web/        source of the page (React); `npm run build` in web/ writes static/app/
static/     app/ (the page, built), index.html (the earlier page, at /classic), agent.html (agent desk), replays/ (guided.json is the Play demo button's recording)
fixtures/   menus, fares, names for the mock endpoints
tests/      unit tests, routing_cases.jsonl, addon_cases.jsonl
scripts/    eval_routing.py, check_languages.py, groq_pace.py (spacing for both)
```
