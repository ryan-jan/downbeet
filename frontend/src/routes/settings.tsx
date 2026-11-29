import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute } from '@tanstack/react-router'
import { CopyIcon, KeyRoundIcon, TrashIcon, UserPlusIcon } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { api, unwrap } from '@/api/client'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { AUTH_KEY, useAuth } from '@/lib/auth'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'

export const Route = createFileRoute('/settings')({
  component: SettingsPage,
})

function SettingsPage() {
  const auth = useAuth()
  return (
    <div className="max-w-3xl space-y-6">
      <h1 className="text-xl font-semibold">Settings</h1>
      <ApiTokens />
      {auth.data?.via === 'session' && <ChangePassword minLength={auth.data.min_password_length} />}
      <Accounts myId={auth.data?.user?.id} minLength={auth.data?.min_password_length ?? 10} />
    </div>
  )
}

function ApiTokens() {
  const queryClient = useQueryClient()
  const tokens = useQuery({
    queryKey: ['tokens'],
    queryFn: () => unwrap(api.GET('/api/auth/tokens')),
  })
  const [name, setName] = useState('')
  // A new token's value, shown until the page is left, because it's never shown again.
  const [created, setCreated] = useState<{ name: string; value: string }>()
  const create = useMutation({
    mutationFn: () => unwrap(api.POST('/api/auth/tokens', { body: { name } })),
    onSuccess: (result) => {
      setCreated({ name: result.token.name, value: result.value })
      setName('')
      queryClient.invalidateQueries({ queryKey: ['tokens'] })
    },
    onError: (error) => toast.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (id: number) =>
      unwrap(api.DELETE('/api/auth/tokens/{token_id}', { params: { path: { token_id: id } } })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['tokens'] }),
    onError: (error) => toast.error(error.message),
  })

  return (
    <Card>
      <CardHeader>
        <CardTitle>API tokens</CardTitle>
        <CardDescription>
          For the <code className="text-xs">downbeet</code> command and scripts. Set one as{' '}
          <code className="text-xs">DOWNBEET_TOKEN</code>, or send it as{' '}
          <code className="text-xs">Authorization: Bearer</code>.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {created && (
          <Alert>
            <KeyRoundIcon />
            <AlertTitle>Copy the token for {created.name} now</AlertTitle>
            <AlertDescription className="space-y-2">
              <p>It won't be shown again.</p>
              <div className="flex gap-2">
                <Input readOnly value={created.value} className="font-mono text-xs" aria-label="New token" />
                <Button
                  variant="outline"
                  size="icon"
                  aria-label="Copy the token"
                  onClick={() =>
                    navigator.clipboard
                      .writeText(created.value)
                      .then(() => toast.success('Copied'))
                      .catch(() => toast.error("Couldn't copy. Select the token and copy it yourself."))
                  }
                >
                  <CopyIcon />
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            create.mutate()
          }}
        >
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="What it's for, such as cron backfill"
            aria-label="Token name"
          />
          <Button type="submit" disabled={!name.trim() || create.isPending}>
            Create token
          </Button>
        </form>
        {tokens.data && tokens.data.length > 0 && (
          <div className="overflow-hidden rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead className="hidden sm:table-cell">Owner</TableHead>
                  <TableHead className="hidden md:table-cell">Last used</TableHead>
                  <TableHead className="w-0" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {tokens.data.map((t) => (
                  <TableRow key={t.id}>
                    <TableCell className="max-w-0 w-full">
                      <span className="block truncate font-medium">{t.name}</span>
                      <span className="block font-mono text-xs text-muted-foreground">{t.prefix}…</span>
                    </TableCell>
                    <TableCell className="hidden sm:table-cell">{t.username}</TableCell>
                    <TableCell className="hidden whitespace-nowrap text-sm text-muted-foreground md:table-cell">
                      {t.last_used_at ? new Date(t.last_used_at).toLocaleString() : 'Never'}
                    </TableCell>
                    <TableCell>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Delete the token ${t.name}`}
                        disabled={remove.isPending}
                        onClick={() => remove.mutate(t.id)}
                      >
                        <TrashIcon />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function ChangePassword({ minLength }: { minLength: number }) {
  const queryClient = useQueryClient()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const change = useMutation({
    mutationFn: () => unwrap(api.POST('/api/auth/password', { body: { current, new: next } })),
    onSuccess: () => {
      // Changing the password ends every session, this one too.
      toast.success('Password changed. Sign in with the new one.')
      queryClient.invalidateQueries({ queryKey: AUTH_KEY })
    },
    onError: (error) => toast.error(error.message),
  })

  return (
    <Card>
      <CardHeader>
        <CardTitle>Password</CardTitle>
        <CardDescription>Changing it signs you out everywhere, here included.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end"
          onSubmit={(event) => {
            event.preventDefault()
            change.mutate()
          }}
        >
          <div className="space-y-2">
            <Label htmlFor="current-password">Current password</Label>
            <Input
              id="current-password"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-password">New password</Label>
            <Input
              id="new-password"
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(e) => setNext(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={!current || next.length < minLength || change.isPending}>
            Change
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}

function Accounts({ myId, minLength }: { myId?: number; minLength: number }) {
  const queryClient = useQueryClient()
  const users = useQuery({
    queryKey: ['users'],
    queryFn: () => unwrap(api.GET('/api/auth/users')),
  })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const add = useMutation({
    mutationFn: () => unwrap(api.POST('/api/auth/users', { body: { username, password } })),
    onSuccess: (user) => {
      toast.success(`Added ${user.username}`)
      setUsername('')
      setPassword('')
      queryClient.invalidateQueries({ queryKey: ['users'] })
    },
    onError: (error) => toast.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (id: number) =>
      unwrap(api.DELETE('/api/auth/users/{user_id}', { params: { path: { user_id: id } } })),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] })
      queryClient.invalidateQueries({ queryKey: ['tokens'] })
    },
    onError: (error) => toast.error(error.message),
  })

  return (
    <Card>
      <CardHeader>
        <CardTitle>Accounts</CardTitle>
        <CardDescription>
          Everyone with an account can do everything, including adding and removing accounts.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <ul className="divide-y rounded-lg border">
          {users.data?.map((u) => (
            <li key={u.id} className="flex items-center gap-2 px-3 py-2 text-sm">
              <span className="mr-auto font-medium">
                {u.username}
                {u.id === myId && <span className="ml-2 text-xs text-muted-foreground">you</span>}
              </span>
              {u.id !== myId && (
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`Remove ${u.username}`}
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(u.id)}
                >
                  <TrashIcon />
                </Button>
              )}
            </li>
          ))}
        </ul>
        <form
          className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]"
          onSubmit={(event) => {
            event.preventDefault()
            add.mutate()
          }}
        >
          <Input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="Username"
            aria-label="New username"
            autoComplete="off"
          />
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder={`Password, ${minLength}+ characters`}
            aria-label="New user's password"
            autoComplete="new-password"
          />
          <Button
            type="submit"
            variant="outline"
            disabled={!username.trim() || password.length < minLength || add.isPending}
          >
            <UserPlusIcon /> Add
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}
