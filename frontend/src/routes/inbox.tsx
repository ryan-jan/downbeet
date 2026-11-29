import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { FolderPlusIcon, InboxIcon, PlayIcon, RotateCcwIcon, SkipForwardIcon } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import type { InboxItem, InboxSource } from '@/api/client'
import { api, unwrap } from '@/api/client'
import { SourceBadge, StateBadge } from '@/components/badges'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { shortFolder } from '@/lib/compare'

const STATES = ['open', 'new', 'in_progress', 'tagged', 'skipped', 'matched', 'all'] as const
const SOURCES = ['lidarr-unmatched', 'proposal', 'folder', 'webhook', 'manual', 'library'] as const
type StateFilter = (typeof STATES)[number]

const STATE_LABELS: Record<StateFilter, string> = {
  open: 'Open',
  new: 'New',
  in_progress: 'In progress',
  tagged: 'Tagged',
  skipped: 'Skipped',
  matched: 'Matched by Lidarr',
  all: 'All',
}

export const Route = createFileRoute('/inbox')({
  // Both filters are optional in the URL, so a plain link to /inbox shows the open items.
  validateSearch: (search: Record<string, unknown>): { state?: StateFilter; source?: InboxSource } => ({
    state: STATES.includes(search.state as StateFilter) ? (search.state as StateFilter) : undefined,
    source: SOURCES.includes(search.source as InboxSource) ? (search.source as InboxSource) : undefined,
  }),
  component: InboxPage,
})

function inboxQuery(state: StateFilter, source?: InboxSource) {
  return {
    queryKey: ['inbox', state, source ?? null],
    queryFn: () => unwrap(api.GET('/api/inbox', { params: { query: { state, source } } })),
  }
}

function InboxPage() {
  const { state = 'open', source } = Route.useSearch()
  const navigate = Route.useNavigate()
  const { data, isLoading, error } = useQuery(inboxQuery(state, source))

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="mr-auto text-xl font-semibold">Inbox</h1>
        <Select
          items={STATES.map((s) => ({ value: s, label: STATE_LABELS[s] }))}
          value={state}
          onValueChange={(value) =>
            navigate({ search: (prev) => ({ ...prev, state: value as StateFilter }) })
          }
        >
          <SelectTrigger className="w-44" aria-label="State">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {STATES.map((s) => (
              <SelectItem key={s} value={s}>
                {STATE_LABELS[s]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          items={[{ value: 'any', label: 'Any source' }, ...SOURCES.map((s) => ({ value: s, label: s }))]}
          value={source ?? 'any'}
          onValueChange={(value) =>
            navigate({
              search: (prev) => ({
                ...prev,
                source: value === 'any' ? undefined : (value as InboxSource),
              }),
            })
          }
        >
          <SelectTrigger className="w-44" aria-label="Source">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="any">Any source</SelectItem>
            {SOURCES.map((s) => (
              <SelectItem key={s} value={s}>
                {s}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <AddFolderDialog />
        <ContinueButton />
      </div>

      {error ? (
        <p className="text-destructive">{error.message}</p>
      ) : isLoading ? (
        <div className="space-y-2">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-12 w-full" />
          ))}
        </div>
      ) : !data?.length ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed py-16 text-center text-muted-foreground">
          <InboxIcon className="size-8" />
          <p>
            Nothing here. Albums Lidarr can't match show up after a Lidarr scan, and you can queue
            any album from the <Link to="/library" className="underline">library</Link>.
          </p>
        </div>
      ) : (
        <InboxTable items={data} />
      )}
    </div>
  )
}

function InboxTable({ items }: { items: InboxItem[] }) {
  const queryClient = useQueryClient()
  const setState = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'skip' | 'reopen' }) =>
      action === 'skip'
        ? unwrap(api.POST('/api/inbox/{item_id}/skip', { params: { path: { item_id: id } } }))
        : unwrap(api.POST('/api/inbox/{item_id}/reopen', { params: { path: { item_id: id } } })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['inbox'] }),
    onError: (error) => toast.error(error.message),
  })

  return (
    <div className="overflow-hidden rounded-xl border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Album</TableHead>
            <TableHead className="hidden md:table-cell">Found by</TableHead>
            <TableHead className="hidden sm:table-cell">Lidarr's guess</TableHead>
            <TableHead>State</TableHead>
            <TableHead className="w-0" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {items.map((item) => (
            <TableRow key={item.id}>
              <TableCell className="max-w-0 w-full">
                <Link
                  to="/albums/$itemId"
                  params={{ itemId: String(item.id) }}
                  className="block truncate font-medium hover:underline"
                >
                  {item.album_title ?? shortFolder(item.folder, 1)}
                </Link>
                <span className="block truncate text-xs text-muted-foreground">
                  {item.artist_name ? `${item.artist_name} · ` : ''}
                  {shortFolder(item.folder)}
                </span>
              </TableCell>
              <TableCell className="hidden md:table-cell">
                <div className="flex flex-wrap gap-1">
                  {item.sources?.map((s) => <SourceBadge key={s} source={s} />)}
                </div>
              </TableCell>
              <TableCell className="hidden text-sm sm:table-cell">
                {item.guess_score != null ? `${item.guess_score}%` : item.guess_release_id ? 'yes' : '–'}
              </TableCell>
              <TableCell>
                <StateBadge state={item.state} />
              </TableCell>
              <TableCell>
                {item.state === 'skipped' || item.state === 'matched' ? (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="Reopen"
                    onClick={() => setState.mutate({ id: item.id, action: 'reopen' })}
                  >
                    <RotateCcwIcon />
                  </Button>
                ) : (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="Skip"
                    onClick={() => setState.mutate({ id: item.id, action: 'skip' })}
                  >
                    <SkipForwardIcon />
                  </Button>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

/** Opens the first open item in pass order, which is where the last pass left off. */
function ContinueButton() {
  const navigate = useNavigate()
  const next = useQuery({
    queryKey: ['inbox', 'next', null],
    queryFn: () => unwrap(api.GET('/api/inbox/next')),
  })
  if (!next.data) return null
  const item = next.data
  return (
    <Button onClick={() => navigate({ to: '/albums/$itemId', params: { itemId: String(item.id) } })}>
      <PlayIcon /> Continue
    </Button>
  )
}

function AddFolderDialog() {
  const [open, setOpen] = useState(false)
  const [folder, setFolder] = useState('')
  const queryClient = useQueryClient()
  const add = useMutation({
    mutationFn: () => unwrap(api.POST('/api/inbox', { body: { folder } })),
    onSuccess: (item) => {
      toast.success(`Added ${shortFolder(item.folder)}`)
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
      setOpen(false)
      setFolder('')
    },
    onError: (error) => toast.error(error.message),
  })

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger render={<Button variant="outline" />}>
        <FolderPlusIcon /> Add folder
      </DialogTrigger>
      <DialogContent>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            add.mutate()
          }}
          className="space-y-4"
        >
          <DialogHeader>
            <DialogTitle>Add a folder</DialogTitle>
            <DialogDescription>
              An album folder inside one of Downbeet's tagging roots, as Downbeet sees it.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label htmlFor="folder">Folder</Label>
            <Input
              id="folder"
              value={folder}
              onChange={(e) => setFolder(e.target.value)}
              placeholder="/music/Portishead/Dummy"
              autoFocus
            />
          </div>
          <DialogFooter>
            <Button type="submit" disabled={!folder.trim() || add.isPending}>
              Add
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
