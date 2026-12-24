// One conversation with the agent: the microphone, the turns, the replies and what the call
// window shows. Plain class, no React; useVoiceAgent subscribes to it.

import type { TranscriptSegment, VoiceSessionMode, VoiceSessionState } from '@/components/ui/voice-session'
import {
  type AgentMessages,
  NetworkError,
  postJson,
  request,
  type SavedSession,
  type SavedTurn,
  type ServerConfig,
  type ServerEvent,
  type TurnResponse,
  type View,
  type ViewAction,
} from '@/lib/api'
import { type Ear, Mic, type Recording, Speaker } from '@/lib/audio'
import { BrowserSTT, hasBrowserSTT, hasBrowserTTS, speakLocal, stopLocalSpeech } from '@/lib/browser-voice'
import { Monitor, type Tracked } from '@/lib/monitor'

const RETRY_DELAYS_MS = [800, 2000, 4000]
const POLL_MS = 2000
const TRACK_MS = 3000
const SILENCE_TIMEOUT_MS = 30_000
const SPEAK_KEY = 'speakReplies'

const NOTICES = {
  micDenied: 'The microphone is blocked, so this is a text chat. To talk, allow the microphone in your browser and start again.',
  micMissing: 'No microphone was found, so this is a text chat. Connect one and start again to talk.',
  budget: 'Voice is switched off for now. You can keep typing and using the buttons.',
  offline: 'Voice is not available right now: anything you say is replaced by a sample sentence, and replies are text only. Type to use your own words.',
  recording: 'The recording could not be opened. Check your internet connection and try again.',
}

type Phase = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'error' | 'ended'
type Turn = { text: string; sttConfidence?: number; voice?: boolean } | { recording: Recording } | { action: ViewAction; label: string }

export interface Handoff {
  handoff_id?: string
  agent?: string
  queue_position?: number
  wait_minutes?: number
  summary?: string
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

/** Typed messages and taps are answered out loud unless the presenter turned that off. */
function savedSpeakTyped() {
  try {
    return localStorage.getItem(SPEAK_KEY) !== '0'
  } catch {
    return true
  }
}

export interface CallSnapshot {
  state: VoiceSessionState
  /** Replaces the component's label where that would mislead, e.g. "Listening" while it isn't. */
  statusLabel?: string
  mode: VoiceSessionMode
  segments: TranscriptSegment[]
  muted: boolean
  handsFree: boolean
  holding: boolean
  /** A turn is with the server. */
  busy: boolean
  /** A person has taken over; the bot stays quiet. */
  paused: boolean
  notice: string | null
  startedAt?: number
  endedAt?: number
  /** What the screen should draw, from the last response. */
  view: View | null
  /** A call is on or being connected, as opposed to a typed or tapped turn without one. */
  inCall: boolean
  /** Buttons on the cards work: nothing is being sent, and it is the bot's turn to answer. */
  canTap: boolean
  /** Who took over, while `paused`. */
  handoff: Handoff | null
  resuming: boolean
  speakTyped: boolean
  /** There is something to download. */
  canSave: boolean
  /** A recording is being fetched. */
  loadingReplay: boolean
  /** Set while a saved session plays, and after it until a new conversation starts. */
  replay: { name: string; turn: number; total: number; done: boolean } | null
}

const newId = () => crypto.randomUUID()

export class Call {
  /** What the internals column shows. */
  readonly monitor = new Monitor(() => this.sessionId)

  private readonly listeners = new Set<() => void>()
  private snapshot: CallSnapshot

  private phase: Phase = 'idle'
  private activity: 'listening' | 'thinking' | 'speaking' | 'interrupted' = 'listening'
  private mode: VoiceSessionMode = 'voice'
  private muted = false
  private handsFree = true
  private voiceOff = false // budget stop
  private busy = false
  private paused = false
  private notice: string | null = null
  private segments: TranscriptSegment[] = []
  private view: View | null = null
  private startedAt?: number
  private endedAt?: number

  private sessionId = newId()
  private savedState: string | null = null
  private clock?: number // when this conversation's first caption appeared
  private queue: Turn[] = []
  private working: AbortSignal | null = null // set while work() runs, so it never runs twice
  private speakingId: string | null = null
  private abort = new AbortController() // replaced when the call ends, so late answers are dropped
  private mic: Mic | null = null
  private browserStt: BrowserSTT | null = null
  private readonly speaker = new Speaker()
  private pollTimer?: number
  private silenceTimer?: number
  private silenceCount = 0
  private lastAgentTs = 0
  private handoff: Handoff | null = null
  private resuming = false
  private trackTimer?: number
  private speakTyped = savedSpeakTyped()
  private savedTurns: SavedTurn[] = [] // for "Save session"
  private replaying: CallSnapshot['replay'] = null
  private loadingReplay = false
  private customerTalking = false // in a recording

  constructor() {
    this.snapshot = this.build()
  }

  // ---- for React ----

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  getSnapshot = () => this.snapshot

  inputLevel = () => {
    if (this.customerTalking) return this.speaker.level()
    return this.mic && (this.handsFree || this.mic.isRecording) ? this.mic.level() : 0
  }
  outputLevel = this.speaker.level

  // ---- call controls ----

  start = async () => {
    if (this.phase !== 'idle' && this.phase !== 'ended' && !this.replaying) return
    this.speaker.unlock()
    if (this.phase === 'ended' || this.replaying) this.newConversation()
    if (this.voiceOff) {
      this.mode = 'text'
      this.update()
      return
    }
    this.notice = null
    this.muted = false
    this.phase = 'connecting'
    this.update()
    const { signal } = this.abort

    // Zero-cost voice path: use browser Web Speech API (STT + TTS) when available.
    if (hasBrowserSTT()) {
      try {
        const stt = new BrowserSTT({
          lang: 'en-IN',
          onTranscript: (text, confidence) => {
            if (signal.aborted || this.muted || this.phase !== 'live' || this.mode !== 'voice') return
            // Ignore echo while the bot's own TTS is playing or while a turn is already in flight.
            if (this.speakingId !== null || this.busy) return
            this.queue.push({ text, sttConfidence: confidence, voice: true })
            void this.work()
          },
          onError: (err) => {
            if (err === 'not-allowed' || err === 'service-not-allowed') {
              this.withoutMic(NOTICES.micDenied)
            }
          },
        })
        this.browserStt = stt
        this.mode = 'voice'
        this.startedAt = Date.now()
        this.endedAt = undefined
        stt.start()
        await this.connect(signal)
        return
      } catch {
        this.browserStt = null
      }
    }

    let mic: Mic
    try {
      mic = await Mic.open({
        ear: this.ear,
        onSpeechStart: this.speechStarted,
        onRecording: this.recorded,
        onLost: () => this.withoutMic(NOTICES.micMissing),
      })
    } catch (e) {
      if (signal.aborted) return
      const denied = e instanceof DOMException && (e.name === 'NotAllowedError' || e.name === 'SecurityError')
      this.withoutMic(denied ? NOTICES.micDenied : NOTICES.micMissing)
      return
    }
    if (signal.aborted) {
      mic.close()
      return
    }
    this.mic = mic
    mic.handsFree = this.handsFree
    this.startedAt = Date.now()
    this.endedAt = undefined
    await this.connect(signal)
  }

  end = () => {
    this.hangUp()
    this.phase = 'ended'
    this.endedAt = Date.now()
    if (this.replaying) {
      this.replaying = { ...this.replaying, done: true }
      this.endedAt = undefined
    } else this.track() // a booking goes on after the call
    this.update()
  }

  /** After "Connection lost": check the server again, then send what was waiting. */
  reconnect = () => {
    if (this.phase !== 'error') return
    this.speaker.unlock()
    this.phase = 'reconnecting'
    this.update()
    void this.connect(this.abort.signal)
  }

  interrupt = () => {
    this.cutReply()
    this.update()
  }

  sendText = (text: string) => {
    text = text.trim()
    if (!text) return
    this.resetSilence()
    this.speaker.unlock()
    if (this.phase === 'ended' || this.replaying) this.newConversation()
    this.cutReply()
    this.mic?.reset()
    this.addSegment({ role: 'user', text, channel: 'text' })
    this.queue.push({ text })
    void this.work()
  }

  /** A button on one of the cards. `label` is what the captions say the customer chose. */
  tap = (action: ViewAction, label: string) => {
    if (!this.canTap()) return
    this.speaker.unlock()
    if (this.phase === 'ended') {
      // Same conversation, without the call: a ride booked in it can still be cancelled.
      this.phase = 'idle'
      this.startedAt = this.endedAt = undefined
    }
    this.cutReply()
    this.mic?.reset()
    this.addSegment({ role: 'user', text: label, channel: 'text' })
    this.queue.push({ action, label })
    void this.work()
  }

  /** Back from the human agent to the bot. */
  resume = async () => {
    if (!this.paused || this.replaying || this.resuming) return
    const { signal } = this.abort
    this.resuming = true
    this.update()
    try {
      const back = await postJson<{ view: View; state: string }>(
        '/api/resume',
        { session_id: this.sessionId, state: this.savedState },
        signal,
      )
      if (signal.aborted) return
      this.savedState = back.state
      this.view = back.view
      this.backToBot()
    } catch {
      if (!signal.aborted) this.addNote('That did not go through. Please try again.')
    } finally {
      this.resuming = false
      this.update()
    }
  }

  setSpeakTyped = (on: boolean) => {
    this.speakTyped = on
    try {
      localStorage.setItem(SPEAK_KEY, on ? '1' : '0')
    } catch {
      // Not remembered; still applied.
    }
    this.update()
  }

  // ---- save and replay ----

  savedSession = () => ({
    version: 2,
    saved: new Date().toISOString(),
    session_id: this.sessionId,
    turns: this.savedTurns,
  })

  /** The guided demo: one recorded conversation, sound included. */
  playDemo = () => this.playRecording('guided')

  /** Fetches static/replays/<name>.json, the only thing a recording needs from the server, and plays it. */
  playRecording = async (name: string) => {
    if (this.loadingReplay) return
    this.speaker.unlock() // now, while the tap still counts
    const { signal } = this.abort
    const { phase, segments } = this
    this.loadingReplay = true
    this.notice = null
    this.update()
    let saved: SavedSession | null = null
    try {
      saved = await request<SavedSession>(`/replays/${encodeURIComponent(name)}.json`, { signal })
    } catch {
      this.notice = NOTICES.recording
    }
    if (signal.aborted) return
    this.loadingReplay = false
    this.update()
    // The customer may have started something else meanwhile.
    if (saved && this.phase === phase && this.segments === segments) await this.replay(saved, name)
  }

  /** Leaves a recording, playing or finished, for a fresh start. */
  stopReplay = () => {
    if (!this.replaying && !this.loadingReplay) return
    this.newConversation()
    this.update()
  }

  /** Plays a saved session as if it were a call. Nothing is sent to the server. */
  replay = async ({ turns }: SavedSession, name: string) => {
    this.newConversation()
    this.speaker.unlock()
    const { signal } = this.abort
    this.notice = null
    this.muted = false
    this.mode = 'voice'
    this.phase = 'live'
    for (const [i, turn] of turns.entries()) {
      this.replaying = { name, turn: i + 1, total: turns.length, done: false }
      this.activity = 'listening'
      this.update()
      await wait(i ? 900 : 400)
      if (signal.aborted) return
      if (turn.transcript) {
        this.addSegment({ role: 'user', text: turn.transcript, channel: turn.voice ? 'voice' : 'text' })
      }
      if (turn.customer_audio) {
        this.customerTalking = true
        await this.speaker.play(turn.customer_audio, () => {})
        this.customerTalking = false
        if (signal.aborted) return
      }
      this.activity = 'thinking'
      this.update()
      const total = turn.events.find((e) => e.type === 'timings')?.total_ms
      await wait(Math.min(2500, typeof total === 'number' ? Math.max(500, total) : 700))
      if (signal.aborted) return
      // The spending shown is this server's, not the recording's.
      this.absorb({ ...turn, events: turn.events.filter((e) => e.type !== 'credits' && e.type !== 'budget_stop') })
      this.paused = turn.paused
      const shown = Date.now()
      await this.say(turn, signal)
      // Silent replies stay up long enough to read.
      if (!signal.aborted && Date.now() - shown < 1000) await wait(1500)
      if (signal.aborted) return
    }
    this.end()
  }

  setMuted = (muted: boolean) => {
    this.muted = muted
    this.update()
  }

  setMode = (mode: VoiceSessionMode) => {
    this.mode = mode
    this.update()
  }

  setHandsFree = (on: boolean) => {
    this.handsFree = on
    this.mic?.reset()
    if (this.mic) this.mic.handsFree = on
    this.settle()
  }

  /** Push-to-talk button or space bar down. */
  press = () => {
    if (this.handsFree || !this.canRecord() || (!this.mic && !this.browserStt)) return
    this.cutReply()
    if (this.mic) this.mic.press()
    else this.browserStt?.start()
    this.activity = 'listening'
    this.update()
  }

  release = () => {
    if (this.handsFree) return
    if (this.mic) this.mic.release()
    else this.browserStt?.stop()
  }

  /** The page is going away. The call can be started again (React mounts twice in development). */
  dispose = () => {
    if (this.phase !== 'idle') this.end()
    this.hangUp()
    this.speaker.close()
  }

  // ---- microphone ----

  private canRecord() {
    return this.phase === 'live' && this.mode === 'voice' && !this.muted && !this.busy
  }

  private ear = (): Ear => (!this.canRecord() ? 'off' : this.speakingId ? 'barge' : 'listen')

  private speechStarted = () => {
    const interrupted = this.cutReply()
    this.activity = interrupted || this.activity === 'interrupted' ? 'interrupted' : 'listening'
    this.update()
  }

  private recorded = (recording: Recording | null) => {
    if (!recording) {
      this.settle()
      return
    }
    this.queue.push({ recording })
    void this.work()
  }

  private withoutMic(notice: string) {
    this.browserStt?.close()
    this.browserStt = null
    this.mic?.close()
    this.mic = null
    this.notice = notice
    this.mode = 'text'
    if (this.phase !== 'error' && this.phase !== 'reconnecting') this.phase = 'idle'
    this.startedAt = undefined
    this.update()
  }

  // ---- turns ----

  /** Wait for the server, trying a few times, then go on with the call. */
  private async connect(signal: AbortSignal) {
    for (const delay of [0, ...RETRY_DELAYS_MS]) {
      await wait(delay)
      if (signal.aborted) return
      try {
        const config = await request<ServerConfig>('/api/config', { signal }, 8000)
        this.phase = this.mic || this.browserStt ? 'live' : 'idle'
        if (config.offline && !this.browserStt) this.notice = NOTICES.offline
        else if (config.total_inr >= config.budget_limit_inr && !this.browserStt) this.stopVoice()
        this.settle()
        void this.work()
        return
      } catch {
        if (signal.aborted) return
        if (this.phase !== 'connecting') this.phase = 'reconnecting'
        this.update()
      }
    }
    this.phase = 'error'
    this.update()
  }

  /** Sends what is queued, one turn at a time. */
  private async work() {
    if (this.working || this.phase === 'connecting' || this.phase === 'reconnecting' || this.phase === 'error') return
    const { signal } = this.abort
    this.working = signal
    await this.drain(signal)
    if (signal.aborted) return
    this.working = null
    this.settle()
  }

  private async drain(signal: AbortSignal) {
    while (this.queue.length && !signal.aborted) {
      const turn = this.queue[0]
      this.busy = true
      this.activity = 'thinking'
      this.update()
      let response: TurnResponse
      try {
        response = await this.post(turn, signal)
      } catch (e) {
        if (signal.aborted) return
        this.busy = false
        if (e instanceof NetworkError) {
          // The turn stays queued and goes out again once the server answers.
          this.phase = 'reconnecting'
          this.update()
          void this.connect(signal)
          return
        }
        this.queue.shift()
        this.addNote('Sorry, something went wrong on our side. Please try that again.')
        continue
      }
      if (signal.aborted) return
      this.queue.shift()
      this.busy = false
      await this.show(turn, response, signal)
    }
  }

  private post(turn: Turn, signal: AbortSignal) {
    if (!('recording' in turn)) {
      const talking = this.phase === 'live' && this.mode === 'voice'
      const rest = {
        session_id: this.sessionId,
        speak: !this.voiceOff && (this.speakTyped || talking),
        state: this.savedState,
      }
      return 'text' in turn
        ? postJson<TurnResponse>(
            '/api/turn',
            {
              ...rest,
              text: turn.text,
              ...(typeof turn.sttConfidence === 'number' ? { stt_confidence: turn.sttConfidence } : {}),
            },
            signal,
          )
        : postJson<TurnResponse>('/api/action', { ...rest, type: turn.action.type, value: turn.action.value }, signal)
    }
    const form = new FormData()
    form.append('audio', turn.recording.wav, 'speech.wav')
    form.append('session_id', this.sessionId)
    form.append('duration_ms', String(Math.round(turn.recording.ms)))
    if (this.savedState) form.append('state', this.savedState)
    return request<TurnResponse>('/api/voice', { method: 'POST', body: form, signal })
  }

  private async show(turn: Turn, response: TurnResponse, signal: AbortSignal) {
    const stopped = response.events.some((e) => e.type === 'budget_stop')
    if (stopped) this.stopVoice()
    this.absorb(response)
    if (response.heard_nothing) {
      this.addNote(stopped ? 'That was not heard. Please type it instead.' : "Didn't catch that. Please say it again.")
      return
    }
    if (response.ignored) {
      // Background noise / side-conversation ignored: keep listening without adding a user bubble or changing state.
      return
    }
    if ('text' in turn && turn.voice) {
      this.resetSilence()
      this.addSegment({ role: 'user', text: response.transcript || turn.text, channel: 'voice' })
    }
    if (response.state) this.savedState = response.state
    const { state: _, ...saved } = response
    this.savedTurns.push({
      ...saved,
      transcript: 'label' in turn ? turn.label : response.transcript,
      at: Date.now(),
      voice: 'recording' in turn,
    })
    if ('recording' in turn) this.addSegment({ role: 'user', text: response.transcript, channel: 'voice' })
    this.track()
    if (response.paused) {
      if (!response.reply && !this.paused) this.addNote('A person is handling this now. They will see your message.')
      this.paused = true
      this.poll()
    } else {
      this.paused = false
      this.handoff = null
    }
    await this.say(response, signal)
    if (!signal.aborted && response.end_call && this.phase === 'live') {
      // Stop mic, timers, and disconnect cleanly after farewell TTS finishes.
      this.end()
    }
  }

  /** The parts of a response the screen draws. Shared by live turns and replays. */
  private absorb({ events, view }: { events: ServerEvent[]; view?: View }) {
    this.monitor.addTurn(events)
    if (view) this.view = view
    const joined = events.find((e) => e.endpoint === 'human_handoff' && e.status === 'ok')
    if (joined) this.handoff = joined.response as Handoff
  }

  /** Captions the reply and speaks it (recorded audio via Speaker, otherwise free browser TTS). */
  private async say(response: { reply: string | null; audio?: string | null; language?: string }, signal: AbortSignal) {
    if (!response.reply) return
    const id = this.addSegment({ role: 'assistant', text: response.reply })
    if (this.voiceOff && !this.replaying) return
    // Something else is already waiting to be sent: don't talk over it.
    if (this.queue.length) return
    if (response.audio) {
      this.speakingId = id
      await this.speaker.play(response.audio, () => {
        this.activity = 'speaking'
        this.update()
      })
      if (!signal.aborted && this.speakingId === id) this.speakingId = null
      return
    }
    const wantVoice = (this.phase === 'live' && this.mode === 'voice') || this.speakTyped
    if (!this.replaying && wantVoice && hasBrowserTTS()) {
      this.speakingId = id
      await speakLocal(response.reply, response.language, () => {
        this.activity = 'speaking'
        this.update()
      })
      if (!signal.aborted && this.speakingId === id) this.speakingId = null
    }
    this.armSilence()
  }

  /** Stop talking, and mark in the captions where the reply was cut. */
  private cutReply() {
    const localStopped = stopLocalSpeech()
    const heard = this.speaker.stop()
    const id = this.speakingId
    this.speakingId = null
    if (localStopped && heard === null) {
      this.activity = 'interrupted'
      return true
    }
    if (heard === null || !id) return false
    this.segments = this.segments.map((s) => {
      if (s.id !== id) return s
      const words = s.text.split(' ')
      const spoken = Math.round(words.length * heard)
      return { ...s, text: words.slice(0, spoken).join(' '), unspoken: words.slice(spoken).join(' '), interrupted: true }
    })
    this.activity = 'interrupted'
    return true
  }

  private stopVoice() {
    this.voiceOff = true
    this.withoutMic(NOTICES.budget)
  }

  // ---- a person takes over ----

  private poll() {
    if (this.pollTimer !== undefined) return
    const { signal } = this.abort
    let seenPaused = false // another server instance may not know about the handoff
    const tick = async () => {
      try {
        const url = `/api/messages?session_id=${encodeURIComponent(this.sessionId)}&after=${this.lastAgentTs}`
        const { paused, messages } = await request<AgentMessages>(url, { signal }, 8000)
        if (!this.paused) return // resumed meanwhile
        for (const m of messages) {
          this.lastAgentTs = Math.max(this.lastAgentTs, m.ts)
          if (m.from === 'agent') this.addSegment({ role: 'assistant', speaker: 'Human agent', text: m.text })
        }
        seenPaused ||= paused
        if (seenPaused && !paused) {
          this.backToBot()
          return
        }
      } catch {
        if (signal.aborted) return
      }
      this.pollTimer = window.setTimeout(tick, POLL_MS)
    }
    this.pollTimer = window.setTimeout(tick, POLL_MS)
  }

  private backToBot() {
    clearTimeout(this.pollTimer)
    this.pollTimer = undefined
    this.paused = false
    this.handoff = null
    this.addNote('You are back with the assistant.')
  }

  // ---- bookings on their way ----

  /** Keeps the receipts current until everything booked is finished. */
  private track() {
    if (this.trackTimer !== undefined || !this.monitor.hasOpenBookings()) return
    const { signal } = this.abort
    this.trackTimer = window.setTimeout(async () => {
      try {
        const url = `/api/track?session_id=${encodeURIComponent(this.sessionId)}`
        const { items } = await request<{ items: Tracked[] }>(url, { signal }, 8000)
        if (!signal.aborted) this.monitor.addTracked(items)
      } catch {
        // The next round may work.
      }
      if (signal.aborted) return
      this.trackTimer = undefined
      this.track()
    }, TRACK_MS)
  }

  // ---- bookkeeping ----

  private canTap() {
    const open = this.phase === 'idle' || this.phase === 'live' || this.phase === 'ended'
    return open && !this.busy && !this.queue.length && !this.paused && !this.replaying
  }

  private resetSilence() {
    clearTimeout(this.silenceTimer)
    this.silenceTimer = undefined
    this.silenceCount = 0
  }

  private armSilence() {
    clearTimeout(this.silenceTimer)
    this.silenceTimer = undefined
    if (this.phase !== 'live' || this.mode !== 'voice' || this.paused || this.replaying || this.busy) return
    this.silenceTimer = window.setTimeout(() => {
      if (this.phase !== 'live' || this.mode !== 'voice' || this.paused || this.busy || this.speakingId) return
      this.silenceCount++
      if (this.silenceCount === 1) {
        this.addSegment({ role: 'assistant', text: 'Are you still there?' })
        if (hasBrowserTTS()) void speakLocal('Are you still there?', 'en-IN')
        this.armSilence()
      } else if (this.silenceCount === 2) {
        this.addSegment({ role: 'assistant', text: 'Would you like to continue with your booking?' })
        if (hasBrowserTTS()) void speakLocal('Would you like to continue with your booking?', 'en-IN')
        this.armSilence()
      } else {
        this.addSegment({ role: 'assistant', text: 'Ending the call due to inactivity. Nothing has been booked or cancelled.' })
        this.end()
      }
    }, SILENCE_TIMEOUT_MS)
  }

  private hangUp() {
    this.resetSilence()
    this.abort.abort()
    this.abort = new AbortController()
    this.cutReply()
    this.browserStt?.close()
    this.browserStt = null
    this.mic?.close()
    this.mic = null
    this.queue = []
    this.working = null
    this.busy = false
    this.customerTalking = false
    this.loadingReplay = false
    clearTimeout(this.pollTimer)
    clearTimeout(this.trackTimer)
    this.pollTimer = this.trackTimer = undefined
  }

  private newConversation() {
    this.hangUp()
    this.phase = 'idle'
    this.activity = 'listening'
    this.sessionId = newId()
    this.savedState = null
    this.segments = []
    this.view = null
    this.paused = false
    this.notice = null
    this.lastAgentTs = 0
    this.handoff = null
    this.savedTurns = []
    this.replaying = null
    this.monitor.reset()
    this.clock = this.startedAt = this.endedAt = undefined
  }

  private addSegment(segment: Omit<TranscriptSegment, 'id' | 'at'>) {
    const id = newId()
    this.clock ??= this.startedAt ?? Date.now()
    this.segments = [...this.segments, { ...segment, id, at: Date.now() - this.clock }]
    this.update()
    return id
  }

  private addNote(text: string) {
    this.addSegment({ role: 'system', text })
  }

  /** Nothing is being sent or said: back to listening, unless the customer is mid-sentence. */
  private settle() {
    if (!this.busy && !this.speakingId && !this.mic?.isRecording) this.activity = 'listening'
    this.update()
  }

  private build(): CallSnapshot {
    const holding = !this.handsFree && (this.mic?.isRecording ?? false)
    let state: VoiceSessionState = this.phase === 'live' ? this.activity : (this.phase as Exclude<Phase, 'live'>)
    let statusLabel: string | undefined
    // Typing without a call still thinks and speaks.
    if (this.replaying) statusLabel = this.replaying.done ? 'Recording finished' : 'Recording'
    if (this.phase === 'idle' && this.activity !== 'listening' && this.activity !== 'interrupted') state = this.activity
    if (this.phase === 'live' && !this.replaying && (state === 'listening' || state === 'interrupted')) {
      if (this.mode === 'text') {
        state = 'listening'
        statusLabel = 'Type a message'
      } else if (this.muted) state = 'muted'
      else if (!this.handsFree && !holding) statusLabel = 'Hold to talk'
    }
    return {
      state,
      statusLabel,
      mode: this.mode,
      segments: this.segments,
      muted: this.muted,
      handsFree: this.handsFree,
      holding,
      busy: this.busy,
      paused: this.paused,
      notice: this.notice,
      startedAt: this.startedAt,
      endedAt: this.endedAt,
      view: this.view,
      inCall: !this.replaying && (this.phase === 'connecting' || this.phase === 'live' || this.phase === 'reconnecting'),
      canTap: this.canTap(),
      handoff: this.handoff,
      resuming: this.resuming,
      speakTyped: this.speakTyped,
      canSave: this.savedTurns.length > 0,
      replay: this.replaying,
      loadingReplay: this.loadingReplay,
    }
  }

  private update() {
    // In text mode nobody can see a mute button, so the mic is off there too.
    this.mic?.setEnabled(!this.muted && this.mode === 'voice')
    this.snapshot = this.build()
    for (const listener of this.listeners) listener()
  }
}
