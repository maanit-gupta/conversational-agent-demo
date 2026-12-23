// Zero-cost browser voice using the built-in Web Speech API:
// - STT: SpeechRecognition / webkitSpeechRecognition (no Sarvam STT credits)
// - TTS: window.speechSynthesis (no Sarvam TTS credits)

interface SpeechRecognitionAlternativeLike {
  transcript: string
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
  private readonly onTranscript: (text: string) => void
  private readonly onError?: (error: string) => void

  constructor(options: {
    lang?: string
    onTranscript: (text: string) => void
    onError?: (error: string) => void
  }) {
    const Ctor = getCtor()
    if (!Ctor) throw new Error('Browser SpeechRecognition is not available')
    this.onTranscript = options.onTranscript
    this.onError = options.onError
    const rec = new Ctor()
    rec.lang = options.lang ?? 'en-IN'
    rec.continuous = true
    rec.interimResults = false

    rec.onresult = (event) => {
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const res = event.results[i]
        if (!res.isFinal) continue
        const text = res[0]?.transcript?.trim()
        if (text) this.onTranscript(text)
      }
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
    if (!this.running) return
    try {
      this.rec.stop()
    } catch {
      // Ignore if already stopped.
    }
    this.running = false
  }

  close() {
    this.shouldRun = false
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
