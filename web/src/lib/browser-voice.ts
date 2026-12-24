// Zero-cost browser voice using the built-in Web Speech API:
// - STT: SpeechRecognition / webkitSpeechRecognition (no Sarvam STT credits)
// - TTS: window.speechSynthesis (no Sarvam TTS credits)

interface SpeechRecognitionAlternativeLike {
  transcript: string
  confidence?: number
}

interface SpeechRecognitionResultLike {
  isFinal: boolean
  0: SpeechRecognitionAlternativeLike
}

interface SpeechRecognitionEventLike {
  resultIndex: number
  results: ArrayLike<SpeechRecognitionResultLike>
}

interface SpeechRecognitionLike {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((event: SpeechRecognitionEventLike) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike

function getCtor(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor
    webkitSpeechRecognition?: SpeechRecognitionCtor
  }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

export function hasBrowserSTT(): boolean {
  return getCtor() !== null
}

export function hasBrowserTTS(): boolean {
  return typeof window !== 'undefined' && 'speechSynthesis' in window && typeof SpeechSynthesisUtterance !== 'undefined'
}

export class BrowserSTT {
  private readonly rec: SpeechRecognitionLike
  private running = false
  private shouldRun = false
  private readonly onTranscript: (text: string, confidence?: number) => void
  private readonly onError?: (error: string) => void
  private pendingChunks: string[] = []
  private pendingConf: number[] = []
  private flushTimer: number | null = null
  private readonly debounceMs: number

  constructor(options: {
    lang?: string
    debounceMs?: number
    onTranscript: (text: string, confidence?: number) => void
    onError?: (error: string) => void
  }) {
    const Ctor = getCtor()
    if (!Ctor) throw new Error('Browser SpeechRecognition is not available')
    this.onTranscript = options.onTranscript
    this.onError = options.onError
    this.debounceMs = options.debounceMs ?? 750
    const rec = new Ctor()
    rec.lang = options.lang ?? 'en-IN'
    rec.continuous = true
    rec.interimResults = false

    rec.onresult = (event) => {
      let added = false
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const res = event.results[i]
        if (!res.isFinal) continue
        const alt = res[0]
        const text = alt?.transcript?.trim()
        if (text && /[\w\u0900-\u097f]/.test(text)) {
          this.pendingChunks.push(text)
          if (typeof alt?.confidence === 'number' && alt.confidence > 0) {
            this.pendingConf.push(alt.confidence)
          }
          added = true
        }
      }
      if (!added) return
      if (this.flushTimer !== null) window.clearTimeout(this.flushTimer)
      this.flushTimer = window.setTimeout(() => {
        this.flushTimer = null
        const combined = this.pendingChunks.join(' ').trim()
        const avgConf = this.pendingConf.length
          ? this.pendingConf.reduce((a, b) => a + b, 0) / this.pendingConf.length
          : undefined
        this.pendingChunks = []
        this.pendingConf = []
        if (combined) this.onTranscript(combined, avgConf)
      }, this.debounceMs)
    }

    rec.onerror = (event) => {
      if (event.error === 'no-speech' || event.error === 'aborted') return
      this.onError?.(event.error)
    }

    rec.onend = () => {
      this.running = false
      if (this.shouldRun) {
        try {
          this.rec.start()
          this.running = true
        } catch {
          // Browser may briefly refuse immediate restart; ignored.
        }
      }
    }

    this.rec = rec
  }

  start() {
    this.shouldRun = true
    if (this.running) return
    try {
      this.rec.start()
      this.running = true
    } catch {
      // Already starting.
    }
  }

  stop() {
    this.shouldRun = false
    if (this.flushTimer !== null) {
      window.clearTimeout(this.flushTimer)
      this.flushTimer = null
    }
    const combined = this.pendingChunks.join(' ').trim()
    this.pendingChunks = []
    if (!this.running) return
    try {
      this.rec.stop()
    } catch {
      // Ignore if already stopped.
    }
    this.running = false
    if (combined) this.onTranscript(combined)
  }

  close() {
    this.shouldRun = false
    if (this.flushTimer !== null) {
      window.clearTimeout(this.flushTimer)
      this.flushTimer = null
    }
    this.pendingChunks = []
    this.rec.onresult = null
    this.rec.onerror = null
    this.rec.onend = null
    try {
      this.rec.abort()
    } catch {
      // Ignore.
    }
    this.running = false
  }
}

let activeUtterance: SpeechSynthesisUtterance | null = null

function pickVoice(language?: string): SpeechSynthesisVoice | null {
  if (!hasBrowserTTS()) return null
  const voices = window.speechSynthesis.getVoices()
  if (!voices.length) return null
  const target = (language === 'hi-IN' ? 'hi-IN' : 'en-IN').toLowerCase()
  return (
    voices.find((v) => v.lang.toLowerCase() === target) ??
    voices.find((v) => v.lang.toLowerCase().startsWith(target.split('-')[0])) ??
    voices.find((v) => v.lang.toLowerCase().startsWith('en')) ??
    voices[0]
  )
}

export function stopLocalSpeech(): boolean {
  if (!hasBrowserTTS()) return false
  const wasSpeaking = activeUtterance !== null || window.speechSynthesis.speaking
  activeUtterance = null
  if (wasSpeaking) {
    try {
      window.speechSynthesis.cancel()
    } catch {
      // Ignore.
    }
  }
  return wasSpeaking
}

export function speakLocal(text: string, language?: string, onStart?: () => void): Promise<void> {
  if (!hasBrowserTTS() || !text.trim()) return Promise.resolve()
  stopLocalSpeech()
  return new Promise<void>((resolve) => {
    const utter = new SpeechSynthesisUtterance(text)
    const voice = pickVoice(language)
    if (voice) utter.voice = voice
    utter.lang = language === 'hi-IN' ? 'hi-IN' : 'en-IN'
    utter.rate = 1.02
    activeUtterance = utter
    utter.onstart = () => onStart?.()
    utter.onend = () => {
      if (activeUtterance === utter) activeUtterance = null
      resolve()
    }
    utter.onerror = () => {
      if (activeUtterance === utter) activeUtterance = null
      resolve()
    }
    try {
      window.speechSynthesis.speak(utter)
    } catch {
      if (activeUtterance === utter) activeUtterance = null
      resolve()
    }
  })
}
