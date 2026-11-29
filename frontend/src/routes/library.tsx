import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { ListPlusIcon, Loader2Icon, LibraryIcon, RefreshCwIcon, SearchIcon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import type { LibraryAlbum } from '@/api/client'
import { api, ApiError, unwrap } from '@/api/client'
import { StateBadge } from '@/components/badges'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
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
import { describeReleaseTag, PAGE_SIZE, sourceFilter, type TaggedFrom } from '@/lib/library'

type Search = { q?: string; artist?: number; from?: TaggedFrom; page?: number }

const FROM_LABELS: Record<TaggedFrom | 'any', string> = {
  any: 'Any source',
  musicbrainz: 'Not from another source yet',
  other: 'From another source',
}

export const Route = createFileRoute('/library')({
  validateSearch: (search: Record<string, unknown>): Search => ({
    q: typeof search.q === 'string' && search.q ? search.q : undefined,
    artist: Number.isInteger(search.artist) ? (search.artist as number) : undefined,
    from: search.from === 'musicbrainz' || search.from === 'other' ? search.from : undefined,
    page: Number.isInteger(search.page) && (search.page as number) > 0 ? (search.page as number) : undefined,
  }),
  component: LibraryPage,
})

function LibraryPage() {
  const { q, artist, from, page = 1 } = Route.useSearch()
  const navigate = Route.useNavigate()
  const filters = { q, artist_id: artist, other_source: sourceFilter(from) }

  const listing = useQuery({
    queryKey: ['library', filters, page],
    queryFn: () =>
      unwrap(
        api.GET('/api/library', {
          params: { query: { ...filters, offset: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } },
        }),
      ),
    placeholderData: keepPreviousData,
  })
  const artists = useQuery({
    queryKey: ['library', 'artists'],
    queryFn: () => unwrap(api.GET('/api/library/artists')),
  })

  const total = listing.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  function setSearch(change: Partial<Search>) {
    // Any change of filter starts again from the first page.
    navigate({ search: (prev) => ({ ...prev, page: undefined, ...change }) })
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="mr-auto">
          <h1 className="text-xl font-semibold">Library</h1>
          <p className="text-sm text-muted-foreground">
            Lidarr's albums with files, as the last scan found them. Queue any of them to tag again.
          </p>
        </div>
        <ScanButton scannedAt={listing.data?.scanned_at} />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <SearchBox key={q ?? ''} initial={q ?? ''} onSearch={(text) => setSearch({ q: text || undefined })} />
        <Select
          items={[
            { value: 'any', label: 'Every artist' },
            ...(artists.data ?? []).map((a) => ({ value: String(a.id), label: a.name })),
          ]}
          value={artist != null ? String(artist) : 'any'}
          onValueChange={(value) =>
            setSearch({ artist: value === 'any' ? undefined : Number(value) })
          }
        >
          <SelectTrigger className="w-52" aria-label="Artist">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="any">Every artist</SelectItem>
            {artists.data?.map((a) => (
              <SelectItem key={a.id} value={String(a.id)}>
                {a.name} ({a.albums})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          items={Object.entries(FROM_LABELS).map(([value, label]) => ({ value, label }))}
          value={from ?? 'any'}
          onValueChange={(value) =>
            setSearch({ from: value === 'any' ? undefined : (value as TaggedFrom) })
          }
        >
          <SelectTrigger className="w-60" aria-label="Tagged from">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {Object.entries(FROM_LABELS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <QueueAllButton total={total} filters={filters} />
      </div>

      {listing.error ? (
        <p className="text-destructive">{listing.error.message}</p>
      ) : !listing.data ? (
        <div className="space-y-2">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-12 w-full" />
          ))}
        </div>
      ) : !listing.data.albums.length ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed py-16 text-center text-muted-foreground">
          <LibraryIcon className="size-8" />
          <p>
            {listing.data.scanned_at
              ? 'No albums match these filters.'
              : 'Scan the library to list the albums Lidarr has files for.'}
          </p>
        </div>
      ) : (
        <>
          <LibraryTable albums={listing.data.albums} />
          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              {total} {total === 1 ? 'album' : 'albums'}
            </span>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => navigate({ search: (prev) => ({ ...prev, page: page - 1 }) })}
              >
                Previous
              </Button>
              <span className="tabular-nums">
                {page} / {pages}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={page >= pages}
                onClick={() => navigate({ search: (prev) => ({ ...prev, page: page + 1 }) })}
              >
                Next
              </Button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

function SearchBox({ initial, onSearch }: { initial: string; onSearch: (text: string) => void }) {
  const [text, setText] = useState(initial)
  return (
    <form
      className="flex gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        onSearch(text.trim())
      }}
    >
      <Input
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Artist or album"
        aria-label="Search"
        className="w-52"
      />
      <Button type="submit" variant="secondary" size="icon" aria-label="Search">
        <SearchIcon />
      </Button>
    </form>
  )
}

function ScanButton({ scannedAt }: { scannedAt?: string | null }) {
  const queryClient = useQueryClient()
  const status = useQuery({
    queryKey: ['library', 'scan'],
    queryFn: () => unwrap(api.GET('/api/library/scan')),
    retry: false,
    // Poll only while a scan runs.
    refetchInterval: (query) => (query.state.data?.state === 'running' ? 1000 : false),
  })
  const running = status.data?.state === 'running'
  // When a scan this page watched finishes, say how it went and show the new index.
  const wasRunning = useRef(false)
  useEffect(() => {
    if (running) {
      wasRunning.current = true
      return
    }
    if (!wasRunning.current || !status.data) return
    wasRunning.current = false
    queryClient.invalidateQueries({ queryKey: ['library'] })
    if (status.data.state === 'failed') toast.error(status.data.error ?? 'The library scan failed')
    else {
      const n = status.data.albums_seen
      toast.success(`Scanned ${n} ${n === 1 ? 'album' : 'albums'}`)
    }
  }, [running, status.data, queryClient])
  const start = useMutation({
    mutationFn: () => unwrap(api.POST('/api/library/scan')),
    onSuccess: (report) => queryClient.setQueryData(['library', 'scan'], report),
    onError: (error) => toast.error(error.message),
  })

  if (status.error instanceof ApiError && status.error.status === 503) {
    return <p className="text-sm text-muted-foreground">Connect Lidarr to list its library.</p>
  }
  return (
    <div className="flex items-center gap-3">
      {scannedAt && !running && (
        <span className="hidden text-sm text-muted-foreground sm:inline">
          Scanned {new Date(scannedAt).toLocaleString()}
        </span>
      )}
      <Button variant="outline" onClick={() => start.mutate()} disabled={running || start.isPending}>
        {running ? <Loader2Icon className="animate-spin" /> : <RefreshCwIcon />}
        {running
          ? `Scanning ${status.data?.albums_seen ?? 0} / ${status.data?.albums_total || '…'}`
          : 'Scan library'}
      </Button>
    </div>
  )
}

type Filters = { q?: string; artist_id?: number; other_source?: boolean }

function useQueue() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: { album_ids?: number[]; matching?: boolean } & Filters) =>
      unwrap(api.POST('/api/library/queue', { body: { matching: false, ...body } })),
    onSuccess: (result) => {
      const parts = [
        `${result.added} queued`,
        result.already_open && `${result.already_open} already in the inbox`,
        result.kept_decision && `${result.kept_decision} already tagged or skipped`,
      ].filter(Boolean)
      toast.success(parts.join(', '))
      queryClient.invalidateQueries({ queryKey: ['library'] })
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
    },
    onError: (error) => toast.error(error.message),
  })
}

function QueueAllButton({ total, filters }: { total: number; filters: Filters }) {
  const queue = useQueue()
  const [open, setOpen] = useState(false)
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger render={<Button className="sm:ml-auto" disabled={!total} />}>
        <ListPlusIcon /> Queue {total} {total === 1 ? 'album' : 'albums'}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Queue {total} albums?</DialogTitle>
          <DialogDescription>
            They go into the inbox in artist and album order. Nothing is searched until you open
            one, and albums you've already tagged or skipped stay as they are.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" />}>Cancel</DialogClose>
          <Button
            disabled={queue.isPending}
            onClick={() => queue.mutate({ matching: true, ...filters }, { onSuccess: () => setOpen(false) })}
          >
            Queue
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function LibraryTable({ albums }: { albums: LibraryAlbum[] }) {
  const queue = useQueue()
  return (
    <div className="overflow-hidden rounded-xl border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Album</TableHead>
            <TableHead className="hidden md:table-cell">Release ID in the files</TableHead>
            <TableHead className="hidden sm:table-cell text-right">Files</TableHead>
            <TableHead className="w-0 text-right">Inbox</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {albums.map((album) => {
            const tag = describeReleaseTag(album)
            return (
              <TableRow key={album.lidarr_album_id}>
                <TableCell className="max-w-0 w-full">
                  <span className="block truncate font-medium">{album.title}</span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {album.artist_name}
                    {album.release_title && album.release_title !== album.title
                      ? ` · ${album.release_title}`
                      : ''}
                  </span>
                </TableCell>
                <TableCell className="hidden md:table-cell">
                  <Badge variant={tag.tone === 'warn' ? 'destructive' : 'outline'} title={tag.detail}>
                    {tag.label}
                  </Badge>
                </TableCell>
                <TableCell className="hidden text-right tabular-nums sm:table-cell">
                  {album.file_count}
                </TableCell>
                <TableCell className="text-right">
                  {album.inbox_item_id != null && album.inbox_state ? (
                    <Link
                      to="/albums/$itemId"
                      params={{ itemId: String(album.inbox_item_id) }}
                      className="inline-flex"
                    >
                      <StateBadge state={album.inbox_state} />
                    </Link>
                  ) : (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={queue.isPending}
                      onClick={() => queue.mutate({ album_ids: [album.lidarr_album_id] })}
                    >
                      <ListPlusIcon /> Queue
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </div>
  )
}
