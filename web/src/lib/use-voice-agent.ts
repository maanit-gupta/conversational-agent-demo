import { useEffect, useState, useSyncExternalStore } from 'react'
import { Call } from '@/lib/call'

const BUTTONS = 'button, a, summary, [role="button"], [role^="menuitem"]'

/** Space is left alone while typing, and on a control reached with the keyboard. A control that
 * was `clicked` keeps the focus too, but there the customer means to talk. */
function spaceIsTaken(target: Element | null, clicked: Element | null) {
  if (!target || target.closest('[data-push-to-talk]')) return false
  if (target.closest('input, textarea, select, [contenteditable="true"]')) return true
  const button = target.closest(BUTTONS)
  return button !== null && button !== clicked
}

/** A call with the agent: `call` has the controls, `monitor` the internals, the rest is what to show. */
export function useVoiceAgent() {
  const [call] = useState(() => new Call())
  const snapshot = useSyncExternalStore(call.subscribe, call.getSnapshot)
  const monitor = useSyncExternalStore(call.monitor.subscribe, call.monitor.getSnapshot)
  useEffect(() => call.dispose, [call])
  useEffect(() => call.monitor.connect(), [call])

  const spaceTalks = !snapshot.handsFree && snapshot.mode === 'voice' && snapshot.startedAt !== undefined && snapshot.endedAt === undefined
  useEffect(() => {
    if (!spaceTalks) return
    let down = false
    let clicked: Element | null = null
    const onPointer = (e: PointerEvent) => {
      clicked = e.target instanceof Element ? e.target.closest(BUTTONS) : null
    }
    const onDown = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || (!down && spaceIsTaken(document.activeElement, clicked))) return
      e.preventDefault()
      if (e.repeat || down) return
      down = true
      call.press()
    }
    const onUp = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || !down) return
      e.preventDefault()
      down = false
      call.release()
    }
    const onBlur = () => {
      down = false
      call.release()
    }
    window.addEventListener('pointerdown', onPointer, true)
    window.addEventListener('keydown', onDown)
    window.addEventListener('keyup', onUp)
    window.addEventListener('blur', onBlur)
    return () => {
      window.removeEventListener('pointerdown', onPointer, true)
      window.removeEventListener('keydown', onDown)
      window.removeEventListener('keyup', onUp)
      window.removeEventListener('blur', onBlur)
      if (down) call.release()
    }
  }, [call, spaceTalks])

  return { call, monitor, ...snapshot }
}
