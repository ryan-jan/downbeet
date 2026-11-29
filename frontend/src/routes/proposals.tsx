import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute } from '@tanstack/react-router'
import { CheckIcon, ExternalLinkIcon, LightbulbIcon, XIcon } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import type { Proposal } from '@/api/client'
import { api, unwrap } from '@/api/client'
import { ScanButton } from '@/components/scan-button'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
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
import { cn, plural } from '@/lib/utils'

const STATUSES = ['pending', 'accepted', 'rejected', 'all'] as const
type Status = (typeof STATUSES)[number]
const STATUS_LABELS: Record<Status, string> = {
  pending: 'Waiting for review',
  accepted: 'Accepted',
  rejected: 'Rejected',
  all: 'All',
}
const STATUS_STYLES: Record<string, string> = {
  pending: 'bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200',
  accepted: 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200',
  rejected: 'bg-muted text-muted-foreground',
}

export const Route = createFileRoute('/proposals')({
  validateSearch: (search: Record<string, unknown>): { status?: Status } => ({
    status: STATUSES.includes(search.status as Status) ? (search.status as Status) : undefined,
  }),
  component: ProposalsPage,
})

function ProposalsPage() {
  const { status = 'pending' } = Route.useSearch()
  const navigate = Route.useNavigate()
  const proposals = useQuery({
    queryKey: ['proposals', status],
    queryFn: () => unwrap(api.GET('/api/proposals', { params: { query: { status } } })),
  })

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="mr-auto max-w-2xl">
          <h1 className="text-xl font-semibold">Proposals</h1>
          <p className="text-sm text-muted-foreground">
            Albums Lidarr couldn't match where its own manual import found a likely release.
            Accepting records the mapping and asks Lidarr to refresh the artist. Rejecting sends the
            album to the inbox to tag by hand.
          </p>
        </div>
        <ScanButton
          queryKey={['proposals', 'scan']}
          status={() => unwrap(api.GET('/api/proposals/scan'))}
          start={() => unwrap(api.POST('/api/proposals/scan'))}
          label="Scan Lidarr"
          progress={(r) => `Scanning ${r.folders_seen} / ${r.folders_total || '…'}`}
          finished={(r) =>
            `Scanned ${plural(r.folders_seen, 'folder')}, ${plural(r.counts?.proposed ?? 0, 'new proposal')}`
          }
          refreshes={[['proposals'], ['inbox']]}
          unavailable="Connect Lidarr to get proposals."
        />
      </div>

      <Select
        items={STATUSES.map((s) => ({ value: s, label: STATUS_LABELS[s] }))}
        value={status}
        onValueChange={(value) =>
          navigate({ search: { status: value === 'pending' ? undefined : (value as Status) } })
        }
      >
        <SelectTrigger className="w-52" aria-label="Status">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {STATUSES.map((s) => (
            <SelectItem key={s} value={s}>
              {STATUS_LABELS[s]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {proposals.error ? (
        <p className="text-destructive">{proposals.error.message}</p>
      ) : !proposals.data ? (
        <div className="space-y-2">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-12 w-full" />
          ))}
        </div>
      ) : !proposals.data.length ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed py-16 text-center text-muted-foreground">
          <LightbulbIcon className="size-8" />
          <p>
            {status === 'pending'
              ? 'Nothing to review. Scan Lidarr to look for albums it could match with a mapping.'
              : 'No proposals here.'}
          </p>
        </div>
      ) : (
        // Keyed by filter, so a selection never carries over to rows that aren't shown.
        <ProposalTable key={status} proposals={proposals.data} />
      )}
    </div>
  )
}

function useDecide() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ ids, accept }: { ids: number[]; accept: boolean }) =>
      unwrap(
        api.POST(accept ? '/api/proposals/accept' : '/api/proposals/reject', {
          body: { ids, all: false },
        }),
      ),
    onSuccess: (decisions, { accept }) => {
      const done = decisions.filter((d) => d.ok).length
      const failed = decisions.filter((d) => !d.ok)
      if (done) toast.success(`${accept ? 'Accepted' : 'Rejected'} ${plural(done, 'proposal')}`)
      for (const d of failed) toast.error(`Proposal ${d.id}: ${d.detail ?? 'refused'}`)
      queryClient.invalidateQueries({ queryKey: ['proposals'] })
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
    },
    onError: (error) => toast.error(error.message),
  })
}

function ProposalTable({ proposals }: { proposals: Proposal[] }) {
  const decide = useDecide()
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const pending = proposals.filter((p) => p.status === 'pending')
  const chosen = pending.filter((p) => selected.has(p.id)).map((p) => p.id)
  const allChosen = pending.length > 0 && chosen.length === pending.length

  function toggle(id: number, on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })
  }

  function run(ids: number[], accept: boolean) {
    decide.mutate({ ids, accept }, { onSuccess: () => setSelected(new Set()) })
  }

  return (
    <div className="space-y-2">
      {pending.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="mr-auto text-muted-foreground">
            {chosen.length ? `${chosen.length} selected` : `${plural(pending.length, 'proposal')} to review`}
          </span>
          <Button size="sm" disabled={!chosen.length || decide.isPending} onClick={() => run(chosen, true)}>
            <CheckIcon /> Accept
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={!chosen.length || decide.isPending}
            onClick={() => run(chosen, false)}
          >
            <XIcon /> Reject
          </Button>
        </div>
      )}
      <div className="overflow-hidden rounded-xl border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-0">
                {pending.length > 0 && (
                  <Checkbox
                    aria-label="Select every proposal waiting for review"
                    checked={allChosen}
                    indeterminate={chosen.length > 0 && !allChosen}
                    onCheckedChange={(on) => setSelected(on ? new Set(pending.map((p) => p.id)) : new Set())}
                  />
                )}
              </TableHead>
              <TableHead>Album</TableHead>
              <TableHead className="hidden lg:table-cell">Files carry</TableHead>
              <TableHead className="hidden sm:table-cell text-right">Score</TableHead>
              <TableHead className="w-0" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {proposals.map((p) => (
              <TableRow key={p.id} data-state={selected.has(p.id) ? 'selected' : undefined}>
                <TableCell>
                  {p.status === 'pending' && (
                    <Checkbox
                      aria-label={`Select ${p.album_title}`}
                      checked={selected.has(p.id)}
                      onCheckedChange={(on) => toggle(p.id, on)}
                    />
                  )}
                </TableCell>
                <TableCell className="max-w-0 w-full">
                  <span className="flex items-center gap-1.5">
                    <span className="truncate font-medium">{p.album_title}</span>
                    {p.lidarr_album_url && (
                      <a
                        href={p.lidarr_album_url}
                        target="_blank"
                        rel="noreferrer"
                        aria-label="Open in Lidarr"
                        className="shrink-0 text-muted-foreground hover:text-foreground"
                      >
                        <ExternalLinkIcon className="size-3.5" />
                      </a>
                    )}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground" title={p.folder}>
                    {p.artist_name} · {plural(p.file_count, 'file')} · {shortFolder(p.folder)}
                  </span>
                  {p.reasons && (
                    <span className="block truncate text-xs text-muted-foreground" title={p.reasons}>
                      {p.reasons}
                    </span>
                  )}
                </TableCell>
                <TableCell className="hidden lg:table-cell">
                  <Badge variant="outline" title={`${p.source} ${p.source_id} → release ${p.release_id}`}>
                    {p.source} {p.source_id}
                  </Badge>
                </TableCell>
                <TableCell className="hidden text-right tabular-nums sm:table-cell">
                  {p.score != null ? `${Math.round(p.score)}%` : '–'}
                </TableCell>
                <TableCell>
                  {p.status === 'pending' ? (
                    <div className="flex justify-end gap-1">
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        aria-label={`Accept ${p.album_title}`}
                        disabled={decide.isPending}
                        onClick={() => run([p.id], true)}
                      >
                        <CheckIcon />
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        aria-label={`Reject ${p.album_title}`}
                        disabled={decide.isPending}
                        onClick={() => run([p.id], false)}
                      >
                        <XIcon />
                      </Button>
                    </div>
                  ) : (
                    <Badge className={cn('border-transparent', STATUS_STYLES[p.status])}>{p.status}</Badge>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  )
}
