import { lazy, Suspense } from 'react'
import { Workspace } from '@/components/workspace'

const Demo = lazy(() => import('@/dev/demo'))
const showDemo = new URLSearchParams(window.location.search).has('component')

export default function App() {
  if (!showDemo) return <Workspace />
  return (
    <main className="bg-muted flex min-h-dvh flex-col items-center justify-center px-4 py-6">
      <Suspense>
        <Demo />
      </Suspense>
    </main>
  )
}
