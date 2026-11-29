import type { QueryClient } from '@tanstack/react-query'
import { createRootRouteWithContext, Link, Outlet } from '@tanstack/react-router'
import { DiscIcon } from 'lucide-react'

import { HealthIndicator } from '@/components/health-indicator'
import { ThemeToggle } from '@/components/theme-toggle'

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: Layout,
})

function Layout() {
  return (
    <div className="min-h-svh bg-background text-foreground">
      <header className="sticky top-0 z-10 border-b bg-background/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-6xl items-center gap-4 px-4">
          <Link to="/inbox" className="flex items-center gap-2 font-semibold">
            <DiscIcon className="size-5" />
            Downbeet
          </Link>
          <nav className="flex items-center gap-1 text-sm">
            <Link
              to="/inbox"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground hover:text-foreground"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Inbox
            </Link>
            <Link
              to="/library"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground hover:text-foreground"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Library
            </Link>
          </nav>
          <div className="ml-auto flex items-center gap-2">
            <HealthIndicator />
            <ThemeToggle />
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">
        <Outlet />
      </main>
    </div>
  )
}
