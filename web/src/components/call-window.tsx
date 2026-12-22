import { HandIcon } from 'lucide-react'
import { BRAND } from '@/brand'
import { CustomerPanel, panelIsBusy } from '@/components/customer-panel'
import { VoiceSession } from '@/components/ui/voice-session'
import { cn } from '@/lib/utils'
import type { Call, CallSnapshot } from '@/lib/call'
import type { MonitorSnapshot } from '@/lib/monitor'

const control =
  'chatcn-focus inline-flex h-9 shrink-0 touch-none items-center gap-1.5 rounded-full px-3 text-sm font-medium select-none disabled:opacity-50'

export function CallWindow({
  call,
  agent,
  monitor,
  actions,
  className,
}: {
  call: Call
  agent: CallSnapshot
  monitor: MonitorSnapshot
  /** Buttons for the window's header, where there is no page around it. */
  actions?: React.ReactNode
  className?: string
}) {
  const { handsFree, holding, busy, muted } = agent
  return (
    <VoiceSession
      title={BRAND.name}
      className={className}
      state={agent.state}
      statusLabel={agent.statusLabel}
      segments={agent.segments}
      mode={agent.mode}
      onModeChange={call.setMode}
      muted={muted}
      onMutedChange={call.setMuted}
      inputLevel={call.inputLevel}
      outputLevel={call.outputLevel}
      startedAt={agent.startedAt}
      endedAt={agent.endedAt}
      onStart={call.start}
      onEnd={call.end}
      errorMessage="We can't reach the assistant. Check your internet connection, then reconnect. Nothing in this conversation is lost."
      onReconnect={call.reconnect}
      onInterrupt={call.interrupt}
      onSendText={call.sendText}
      inCall={agent.inCall}
      actions={actions}
      compact={panelIsBusy(agent)}
      panel={<CustomerPanel agent={agent} monitor={monitor} onTap={call.tap} onResume={call.resume} onPlayDemo={call.playDemo} onStopReplay={call.stopReplay} />}
      controls={{
        children: (
          <>
            <button
              type="button"
              aria-pressed={!handsFree}
              aria-label="Push to talk"
              title={handsFree ? 'Switch to push-to-talk' : 'Switch to hands-free'}
              onClick={() => call.setHandsFree(!handsFree)}
              className={cn(
                control,
                'text-(color:--chatcn-fg-muted) hover:bg-(color:--chatcn-fill-hover)',
                !handsFree && 'bg-(color:--chatcn-fill) text-(color:--chatcn-fg)',
              )}
            >
              <HandIcon aria-hidden="true" className="size-4" />
            </button>
            {handsFree ? null : (
              <button
                type="button"
                data-push-to-talk
                autoFocus
                disabled={busy || muted}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId)
                  call.press()
                }}
                onPointerUp={call.release}
                onPointerCancel={call.release}
                onContextMenu={(e) => e.preventDefault()}
                className={cn(
                  control,
                  'shadow-(--chatcn-shadow-border)',
                  holding && 'bg-(color:--chatcn-fg) text-(color:--chatcn-bg)',
                )}
              >
                {holding ? 'Release to send' : 'Hold to talk'}
              </button>
            )}
          </>
        ),
      }}
    />
  )
}
