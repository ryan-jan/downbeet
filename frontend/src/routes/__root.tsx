import type { QueryClient } from '@tanstack/react-query'
import { createRootRouteWithContext, Link, Outlet } from '@tanstack/react-router'
import { DiscIcon } from 'lucide-react'

import { AuthGate, UserMenu } from '@/components/auth'
import { HealthIndicator } from '@/components/health-indicator'
import { ThemeToggle } from '@/components/theme-toggle'

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: Layout,
})

function Layout() {
  return (
    <AuthGate>
      <Pages />
    </AuthGate>
  )
}

function Pages() {
  return (
    <div className="min-h-svh bg-background text-foreground">
      <header className="sticky top-0 z-10 border-b bg-background/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-6xl items-center gap-2 px-4 sm:gap-4">
          <Link to="/inbox" className="flex shrink-0 items-center gap-2 font-semibold" aria-label="Downbeet">
            <DiscIcon className="size-5" />
            {/* The name gives way to the nav on a phone. */}
            <span className="hidden sm:inline">Downbeet</span>
          </Link>
          <nav className="flex min-w-0 items-center gap-0.5 overflow-x-auto text-sm sm:gap-1">
            <Link
              to="/inbox"
              className="shrink-0 rounded-md px-2 py-1.5 text-muted-foreground hover:text-foreground sm:px-2.5"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Inbox
            </Link>
            <Link
              to="/library"
              className="shrink-0 rounded-md px-2 py-1.5 text-muted-foreground hover:text-foreground sm:px-2.5"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Library
            </Link>
            <Link
              to="/proposals"
              className="shrink-0 rounded-md px-2 py-1.5 text-muted-foreground hover:text-foreground sm:px-2.5"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Proposals
            </Link>
            <Link
              to="/mappings"
              className="shrink-0 rounded-md px-2 py-1.5 text-muted-foreground hover:text-foreground sm:px-2.5"
              activeProps={{ className: 'bg-muted text-foreground' }}
            >
              Mappings
            </Link>
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-2">
            <HealthIndicator />
            <ThemeToggle />
            <UserMenu />
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">
        <Outlet />
      </main>
    </div>
  )
}
