// Microphone capture and speech playback for a call.
//
// The mic is captured as raw PCM and sent as 16 kHz WAV. A rolling pre-roll keeps the half
// second before speech was detected, so a hands-free call doesn't clip the first word.

const RATE = 16_000
const PREROLL_S = 0.6
const CHUNK = 2048

const SPEECH = 0.02 // Base RMS level that counts as talking
const NOISE_FLOOR_INIT = 0.006 // Initial ambient estimate before adaptation
const NOISE_ADAPT_ALPHA = 0.04 // Slow EMA so fans/AC adapt without eating speech
const NOISE_MARGIN = 2.6 // Speech must exceed noiseFloor * margin
const MAX_ADAPT_THRESHOLD = 0.065 // Cap so loud rooms don't mute soft valid answers
const BOT_TALKING = 1.8 // times louder over the bot: echo cancellation leaves some of its audio
const CLIP_LIMIT = 0.98 // Prevent harsh digital clipping
const SILENCE_MS = 900
const START_MS = 120
const BARGE_MS = 250
const MAX_REC_MS = 25_000
const MIN_REC_MS = 320 // Preserve short valid answers ("yes", "no", "skip", "two")

export interface Recording {
  wav: Blob
  ms: number
}

/** What the microphone may do right now. "barge": only loud, sustained speech counts. */
export type Ear = 'off' | 'listen' | 'barge'

interface MicOptions {
  /** Asked for every chunk while hands-free. */
  ear: () => Ear
  onSpeechStart: () => void
  /** null: too short to be speech. */
  onRecording: (recording: Recording | null) => void
  /** The device went away in the middle of a call. */
  onLost: () => void
}

function rms(samples: Float32Array) {
  let sum = 0
  for (const x of samples) sum += x * x
  return Math.sqrt(sum / samples.length)
}

/** RMS of speech is small; stretch it to the 0–1 the orb and the meters expect. */
const toLevel = (value: number) => Math.min(1, value * 6)

function toWav(chunks: Float32Array[], inRate: number): Recording {
  const total = chunks.reduce((n, c) => n + c.length, 0)
  const all = new Float32Array(total)
  let offset = 0
  for (const c of chunks) {
    all.set(c, offset)
    offset += c.length
  }
  const ratio = inRate / RATE
  const length = Math.floor(total / ratio)
  const buffer = new ArrayBuffer(44 + length * 2)
  const pcm = new Int16Array(buffer, 44)
  for (let i = 0; i < length; i++) {
    // Average each window: a cheap low-pass before downsampling.
    const from = Math.floor(i * ratio)
    const to = Math.max(from + 1, Math.min(total, Math.floor((i + 1) * ratio)))
    let sum = 0
    for (let j = from; j < to; j++) sum += all[j]
    const v = Math.max(-CLIP_LIMIT, Math.min(CLIP_LIMIT, sum / (to - from)))
    pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff
  }
  const d = new DataView(buffer)
  const text = (at: number, s: string) => [...s].forEach((ch, i) => d.setUint8(at + i, ch.charCodeAt(0)))
  text(0, 'RIFF')
  d.setUint32(4, 36 + length * 2, true)
  text(8, 'WAVEfmt ')
  d.setUint32(16, 16, true)
  d.setUint16(20, 1, true) // PCM
  d.setUint16(22, 1, true) // mono
  d.setUint32(24, RATE, true)
  d.setUint32(28, RATE * 2, true)
  d.setUint16(32, 2, true)
  d.setUint16(34, 16, true)
  text(36, 'data')
  d.setUint32(40, length * 2, true)
  return { wav: new Blob([buffer], { type: 'audio/wav' }), ms: (length / RATE) * 1000 }
}

export class Mic {
  handsFree = true
  private readonly options: MicOptions
  private readonly stream: MediaStream
  private readonly ctx: AudioContext
  private readonly processor: ScriptProcessorNode
  private preroll: Float32Array[] = []
  private recording: Float32Array[] | null = null
  private recordedMs = 0
  private loudMs = 0
  private quietMs = 0
  private current = 0
  private noiseFloor = NOISE_FLOOR_INIT
  private enabled = true
  private appliedSettings: MediaTrackSettings | null = null

  /** Asks for permission. Rejects with the browser's DOMException when there is no microphone. */
  static async open(options: MicOptions & { autoGainControl?: boolean }) {
    if (!navigator.mediaDevices?.getUserMedia) throw new DOMException('No microphone access here', 'NotSupportedError')
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: options.autoGainControl ?? false, // Disabled by default to avoid amplifying distant chatter
        channelCount: 1,
      },
    })
    const ctx = new AudioContext()
    if (ctx.state === 'suspended') await ctx.resume()
    return new Mic(stream, ctx, options)
  }

  private constructor(stream: MediaStream, ctx: AudioContext, options: MicOptions) {
    this.stream = stream
    this.ctx = ctx
    this.options = options
    const track = stream.getAudioTracks()[0]
    this.appliedSettings = track?.getSettings?.() ?? null
    this.processor = ctx.createScriptProcessor(CHUNK, 1, 1)
    this.processor.onaudioprocess = (e) => this.hear(new Float32Array(e.inputBuffer.getChannelData(0)))
    const silent = ctx.createGain()
    silent.gain.value = 0
    ctx.createMediaStreamSource(stream).connect(this.processor)
    this.processor.connect(silent)
    silent.connect(ctx.destination)
    for (const track of stream.getTracks()) track.onended = () => this.options.onLost()
  }

  /** Developer diagnostics for live microphone, noise floor, and adaptive VAD threshold. */
  getDiagnostics() {
    const threshold = Math.min(MAX_ADAPT_THRESHOLD, Math.max(SPEECH, this.noiseFloor * NOISE_MARGIN))
    return {
      rms: Number(this.current.toFixed(4)),
      noiseFloor: Number(this.noiseFloor.toFixed(4)),
      adaptiveThreshold: Number(threshold.toFixed(4)),
      appliedSettings: this.appliedSettings,
    }
  }

  get isRecording() {
    return this.recording !== null
  }

  level = () => toLevel(this.current)

  /** Off means the browser itself sends silence. Whatever was being recorded is dropped. */
  setEnabled(on: boolean) {
    if (on === this.enabled) return
    this.enabled = on
    for (const track of this.stream.getTracks()) track.enabled = on
    this.reset()
  }

  /** Push-to-talk: the button went down. */
  press() {
    if (this.enabled && !this.recording) this.begin([])
  }

  /** Push-to-talk: the button came up. */
  release() {
    if (this.recording) this.finish()
  }

  reset() {
    this.recording = null
    this.preroll = []
    this.loudMs = this.quietMs = this.current = 0
  }

  close() {
    this.reset()
    this.processor.onaudioprocess = null
    for (const track of this.stream.getTracks()) {
      track.onended = null
      track.stop()
    }
    void this.ctx.close()
  }

  private begin(chunks: Float32Array[]) {
    this.recording = chunks
    this.recordedMs = this.quietMs = this.loudMs = 0
    this.preroll = []
  }

  private finish() {
    const chunks = this.recording ?? []
    this.recording = null
    this.quietMs = this.loudMs = 0
    const recording = toWav(chunks, this.ctx.sampleRate)
    this.options.onRecording(recording.ms < MIN_REC_MS ? null : recording)
  }

  private hear(chunk: Float32Array) {
    if (!this.enabled) return
    const ms = (chunk.length / this.ctx.sampleRate) * 1000
    const value = rms(chunk)
    this.current = Math.max(value, this.current * 0.8) // falls gently, so the meter doesn't flicker
    const threshold = Math.min(MAX_ADAPT_THRESHOLD, Math.max(SPEECH, this.noiseFloor * NOISE_MARGIN))

    if (this.recording) {
      this.recording.push(chunk)
      this.recordedMs += ms
      this.quietMs = value > threshold ? 0 : this.quietMs + ms
      if (this.recordedMs > MAX_REC_MS || (this.handsFree && this.quietMs > SILENCE_MS)) this.finish()
      return
    }

    // Track ambient noise floor slowly during non-speech frames (handles fans/AC/traffic).
    if (value < threshold) {
      this.noiseFloor = this.noiseFloor * (1 - NOISE_ADAPT_ALPHA) + value * NOISE_ADAPT_ALPHA
    }

    this.preroll.push(chunk)
    const keep = Math.ceil((PREROLL_S * this.ctx.sampleRate) / CHUNK)
    if (this.preroll.length > keep) this.preroll.splice(0, this.preroll.length - keep)

    const ear = this.handsFree ? this.options.ear() : 'off'
    this.loudMs = value > (ear === 'barge' ? threshold * BOT_TALKING : threshold) ? this.loudMs + ms : 0
    if (ear === 'off' || this.loudMs <= (ear === 'barge' ? BARGE_MS : START_MS)) return
    this.begin([...this.preroll])
    this.options.onSpeechStart()
  }
}

/** Plays the agent's replies, one at a time. */
export class Speaker {
  private ctx: AudioContext | null = null
  private analyser: AnalyserNode | null = null
  private samples = new Float32Array(1024)
  private playing: { source: AudioBufferSourceNode; startedAt: number; duration: number; done: () => void } | null = null
  private turn = 0

  /** Call from a tap or key press: browsers only let audio start after one. */
  unlock() {
    if (!this.ctx) {
      this.ctx = new AudioContext()
      this.analyser = this.ctx.createAnalyser()
      this.analyser.fftSize = this.samples.length
      this.analyser.connect(this.ctx.destination)
    }
    if (this.ctx.state === 'suspended') void this.ctx.resume()
  }

  /** Resolves when the audio ends or is stopped. Audio that can't be decoded is skipped. */
  async play(base64: string, onStart: () => void) {
    this.stop()
    this.unlock()
    const turn = this.turn
    const ctx = this.ctx!
    let buffer: AudioBuffer
    try {
      buffer = await ctx.decodeAudioData(Uint8Array.from(atob(base64), (c) => c.charCodeAt(0)).buffer)
    } catch {
      return
    }
    // Stopped while decoding, or the browser is still holding audio back.
    if (turn !== this.turn || ctx.state !== 'running') return
    await new Promise<void>((resolve) => {
      const source = ctx.createBufferSource()
      source.buffer = buffer
      source.connect(this.analyser!)
      const done = () => {
        if (this.playing?.source === source) this.playing = null
        resolve()
      }
      source.onended = done
      this.playing = { source, startedAt: ctx.currentTime, duration: buffer.duration, done }
      source.start()
      onStart()
    })
  }

  /** Stops at once. Returns how much of the reply was heard (0–1), or null if nothing was playing. */
  stop(): number | null {
    this.turn++
    if (!this.playing) return null
    const { source, startedAt, duration, done } = this.playing
    const heard = Math.min(1, Math.max(0, (this.ctx!.currentTime - startedAt) / duration))
    done()
    source.stop()
    return heard
  }

  level = () => {
    if (!this.playing || !this.analyser) return 0
    this.analyser.getFloatTimeDomainData(this.samples)
    return toLevel(rms(this.samples))
  }

  close() {
    this.stop()
    void this.ctx?.close()
    this.ctx = this.analyser = null
  }
}
