// The page: the call window, which holds everything the customer sees, and the internals beside it.
// Under 860 px the window fills the screen and the internals open as a drawer.

import { useEffect, useState, useSyncExternalStore } from 'react'
import { Dialog } from '@base-ui/react/dialog'
import { ActivityIcon, MinimizeIcon, MoonIcon, PresentationIcon, SunIcon, XIcon } from 'lucide-react'
import { BRAND } from '@/brand'
import { CallWindow } from '@/components/call-window'
import { Internals } from '@/components/internals'
import { Button } from '@/components/ui/button'
import { useTheme } from '@/lib/theme'
import { useVoiceAgent } from '@/lib/use-voice-agent'
import { cn } from '@/lib/utils'

const WIDE = window.matchMedia('(min-width: 860px)')

function useWide() {
  return useSyncExternalStore(
    (changed) => {
      WIDE.addEventListener('change', changed)
      return () => WIDE.removeEventListener('change', changed)
    },
    () => WIDE.matches,
  )
}

/** Presentation mode, kept in the address as ?present so a link can open in it. */
function usePresenting() {
  const [presenting, setPresenting] = useState(() => new URLSearchParams(window.location.search).has('present'))
  const set = (on: boolean) => {
    const url = new URL(window.location.href)
    if (on) url.searchParams.set('present', '')
    else url.searchParams.delete('present')
    window.history.replaceState(null, '', url)
    setPresenting(on)
  }
  return [presenting, set] as const
}

function Logo() {
  return (
    <p className="flex min-w-0 items-center gap-2 font-medium">
      <svg viewBox="0 0 24 24" aria-hidden="true" className="size-5 shrink-0 text-(--brand)" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d={BRAND.mark} />
      </svg>
      <span className="truncate">{BRAND.logoText}</span>
    </p>
  )
}

export function Workspace() {
  const { call, monitor, ...agent } = useVoiceAgent()
  const [theme, setTheme] = useTheme()
  const [presenting, setPresenting] = usePresenting()
  const [drawerOpen, setDrawerOpen] = useState(false)
  const wide = useWide()

  // /?replay=demo plays static/replays/demo.json.
  useEffect(() => {
    const name = new URLSearchParams(window.location.search).get('replay')
    if (name === null) return
    void call.playRecording(name || 'demo')
    return call.stopReplay
  }, [call])

  const dark = theme === 'dark'
  const themeLabel = dark ? 'Switch to light theme' : 'Switch to dark theme'
  const presentLabel = presenting ? 'Leave presentation mode' : 'Presentation mode'
  const buttons = (
    <div className="flex shrink-0 items-center gap-0.5">
      <Button variant="ghost" size="icon" aria-label={themeLabel} title={themeLabel} onClick={() => setTheme(dark ? 'light' : 'dark')}>
        {dark ? <SunIcon /> : <MoonIcon />}
      </Button>
      {wide || presenting ? (
        <Button variant="ghost" size="icon" aria-label={presentLabel} title={presentLabel} onClick={() => setPresenting(!presenting)}>
          {presenting ? <MinimizeIcon /> : <PresentationIcon />}
        </Button>
      ) : null}
      {wide || presenting ? null : (
        <Button variant="ghost" size="icon" aria-label="Show internals" title="Show internals" onClick={() => setDrawerOpen(true)}>
          <ActivityIcon />
        </Button>
      )}
    </div>
  )

  return (
    <div className="bg-muted flex h-dvh flex-col overflow-hidden">
      {wide ? (
        <header className="flex h-11 shrink-0 items-center justify-between px-4">
          <Logo />
          {buttons}
        </header>
      ) : null}
      <div className={cn('flex min-h-0 flex-1 justify-center gap-4', wide && 'px-4 pb-4')}>
        <main className={cn('min-w-0 flex-1', presenting && wide && 'max-w-5xl')}>
          <CallWindow
            call={call}
            agent={agent}
            monitor={monitor}
            actions={wide ? null : buttons}
            className={wide ? 'rounded-(--chatcn-radius-2xl) shadow-(--chatcn-shadow-sm)' : undefined}
          />
        </main>
        {wide && !presenting ? (
          <aside aria-label="Internals" className="chatcn-scroll w-[clamp(20rem,36%,30rem)] shrink-0 overflow-y-auto rounded-xl">
            <Internals call={call} agent={agent} monitor={monitor} />
          </aside>
        ) : null}
      </div>
      <Dialog.Root open={drawerOpen && !wide && !presenting} onOpenChange={setDrawerOpen}>
        <Dialog.Portal>
          <Dialog.Backdrop className="fixed inset-0 z-40 bg-black/40 transition-opacity data-ending-style:opacity-0 data-starting-style:opacity-0 motion-reduce:transition-none" />
          <Dialog.Popup className="bg-muted text-foreground fixed inset-y-0 right-0 z-50 flex w-[min(26rem,92vw)] flex-col shadow-xl transition-transform duration-200 outline-none data-ending-style:translate-x-full data-starting-style:translate-x-full motion-reduce:transition-none">
            <div className="flex h-12 shrink-0 items-center justify-between ps-4 pe-2">
              <Dialog.Title className="font-medium">Internals</Dialog.Title>
              <Dialog.Close render={<Button variant="ghost" size="icon" aria-label="Close internals" />}>
                <XIcon />
              </Dialog.Close>
            </div>
            <div className="chatcn-scroll min-h-0 flex-1 overflow-y-auto px-3 pb-3">
              <Internals call={call} agent={agent} monitor={monitor} onSent={() => setDrawerOpen(false)} />
            </div>
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  )
}
