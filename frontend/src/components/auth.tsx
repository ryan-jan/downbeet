import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { DiscIcon, LogOutIcon, SettingsIcon, UserIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

import type { AuthStatus } from '@/api/client'
import { api, SIGNED_OUT, unwrap } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Skeleton } from '@/components/ui/skeleton'
import { AUTH_KEY, useAuth } from '@/lib/auth'

/**
 * Shows the pages only to someone signed in. Otherwise it's the sign-in form, or, before there's
 * any account, the form that makes the first one.
 */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const auth = useAuth()

  // Any API call refused for want of a session sends the user back here.
  useEffect(() => {
    const onSignedOut = () => queryClient.invalidateQueries({ queryKey: AUTH_KEY })
    window.addEventListener(SIGNED_OUT, onSignedOut)
    return () => window.removeEventListener(SIGNED_OUT, onSignedOut)
  }, [queryClient])

  if (auth.error) {
    return <p className="p-6 text-destructive">Downbeet isn't answering: {auth.error.message}</p>
  }
  if (!auth.data) {
    return (
      <div className="mx-auto max-w-sm p-6">
        <Skeleton className="h-64 w-full" />
      </div>
    )
  }
  if (!auth.data.user) return <SignIn status={auth.data} />
  return children
}

function SignIn({ status }: { status: AuthStatus }) {
  const queryClient = useQueryClient()
  const setup = status.setup_needed
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const submit = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST(setup ? '/api/auth/setup' : '/api/auth/login', { body: { username, password } }),
      ),
    // Everything cached before was fetched while signed out.
    onSuccess: () => queryClient.invalidateQueries(),
    onError: (error) => toast.error(error.message),
  })
  const tooShort = setup && password.length < status.min_password_length

  return (
    <div className="flex min-h-svh items-center justify-center bg-background p-4 text-foreground">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <div className="mb-2 flex items-center gap-2 font-semibold">
            <DiscIcon className="size-5" /> Downbeet
          </div>
          <CardTitle>{setup ? 'Create the first account' : 'Sign in'}</CardTitle>
          <CardDescription>
            {setup
              ? "Downbeet has no accounts yet. The one you make now can add others. Do this before anyone else on your network does."
              : status.proxy
                ? 'Sign in here, or through your single sign-on.'
                : 'Downbeet writes tags to your library, so it needs you to sign in.'}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault()
              submit.mutate()
            }}
          >
            <div className="space-y-2">
              <Label htmlFor="username">Username</Label>
              <Input
                id="username"
                autoComplete="username"
                autoFocus
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete={setup ? 'new-password' : 'current-password'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              {setup && (
                <p className="text-xs text-muted-foreground">
                  At least {status.min_password_length} characters.
                </p>
              )}
            </div>
            <Button
              type="submit"
              className="w-full"
              disabled={!username.trim() || !password || tooShort || submit.isPending}
            >
              {setup ? 'Create account' : 'Sign in'}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

export function UserMenu() {
  const queryClient = useQueryClient()
  const auth = useAuth()
  const logout = useMutation({
    mutationFn: () => unwrap(api.POST('/api/auth/logout')),
    onSuccess: () => {
      // Drop what was fetched while signed in, then show the sign-in form.
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== AUTH_KEY[0] })
      queryClient.setQueryData<AuthStatus>(AUTH_KEY, (old) =>
        old ? { ...old, user: null, via: null } : old,
      )
    },
    onError: (error) => toast.error(error.message),
  })
  const user = auth.data?.user
  if (!user) return null

  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon" aria-label="Account" />}>
        <UserIcon />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuGroup>
          <DropdownMenuLabel>
            {user.username}
            {auth.data?.via === 'proxy' && (
              <span className="block text-xs font-normal text-muted-foreground">
                Signed in by your proxy
              </span>
            )}
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem render={<Link to="/settings" />}>
          <SettingsIcon /> Settings
        </DropdownMenuItem>
        {auth.data?.via === 'session' && (
          <DropdownMenuItem onClick={() => logout.mutate()}>
            <LogOutIcon /> Sign out
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
