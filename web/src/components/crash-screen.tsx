import { Component, type ReactNode } from 'react'
import { Button } from '@/components/ui/button'

/** Shown instead of a blank page when something on it breaks. */
export class CrashScreen extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false }

  static getDerivedStateFromError() {
    return { broken: true }
  }

  render() {
    if (!this.state.broken) return this.props.children
    return (
      <main role="alert" className="flex min-h-dvh flex-col items-center justify-center gap-3 px-4 text-center">
        <h1 className="font-medium">This page stopped working</h1>
        <p className="text-muted-foreground text-sm">Reload it to start again. Anything already booked is still booked.</p>
        <Button size="lg" onClick={() => window.location.reload()}>
          Reload the page
        </Button>
      </main>
    )
  }
}
