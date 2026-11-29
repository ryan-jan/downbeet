import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, useNavigate } from '@tanstack/react-router'
import { Loader2Icon } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'

import type { Candidate, InboxItem, TaggingJob } from '@/api/client'
import { api, isMatch, isPreview, unwrap } from '@/api/client'
import type { SearchRequest } from '@/components/album'
import {
  AlbumHeader,
  ApplyPanel,
  CandidateList,
  ComparePanel,
  SearchPanel,
} from '@/components/album'
import { MusicBrainzPanel } from '@/components/musicbrainz'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Card, CardContent } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import type { ApplyFields, Confirmation } from '@/lib/confirm'
import { applyFields, candidateKey, needsConfirmation } from '@/lib/confirm'
import { useHotkeys } from '@/lib/hotkeys'
import { isFinished, useJob } from '@/lib/jobs'

export const Route = createFileRoute('/albums/$itemId')({
  component: AlbumPage,
})

function AlbumPage() {
  const { itemId } = Route.useParams()
  const id = Number(itemId)
  const item = useQuery({
    queryKey: ['inbox-item', id],
    queryFn: () => unwrap(api.GET('/api/inbox/{item_id}', { params: { path: { item_id: id } } })),
  })

  if (item.error) return <p className="text-destructive">{item.error.message}</p>
  if (!item.data) return <Skeleton className="h-40 w-full" />
  return <Album key={item.data.id} item={item.data} />
}

function Album({ item }: { item: InboxItem }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const idInput = useRef<HTMLInputElement>(null)
  const [selected, setSelected] = useState(0)
  const [previewJob, setPreviewJob] = useState<TaggingJob>()
  const [applyJob, setApplyJob] = useState<TaggingJob>()

  // Reopening an album shows its last search instead of asking every source again.
  const recent = useQuery({
    queryKey: ['jobs', item.folder],
    queryFn: () =>
      unwrap(
        api.GET('/api/tagging/jobs', { params: { query: { folder: item.folder, kind: 'preview' } } }),
      ),
  })

  const search = useMutation({
    mutationFn: (request: SearchRequest) =>
      unwrap(api.POST('/api/tagging/preview', { body: { folder: item.folder, ...request } })),
    onSuccess: (job) => {
      setPreviewJob(job)
      setSelected(0)
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
    },
    onError: (error) => toast.error(error.message),
  })

  // The folder's last search, until a new one is started on this page.
  const lastSearch = recent.data?.find((j) => j.state !== 'failed')

  // A folder that has never been searched gets a search as soon as the page opens.
  const started = useRef(false)
  useEffect(() => {
    if (!recent.isSuccess || started.current) return
    started.current = true
    if (!lastSearch) search.mutate({})
  }, [recent.isSuccess, lastSearch, search])

  const preview = useJob(previewJob ?? lastSearch)
  const result = isPreview(preview?.result) ? preview.result : undefined
  const candidates = result?.candidates ?? []
  const chosen: Candidate | undefined = candidates[selected]

  // MusicBrainz matches for candidates from other sources, one job per candidate (ADR 0002).
  const [matchJobs, setMatchJobs] = useState<Record<string, TaggingJob>>({})
  const [confirmations, setConfirmations] = useState<Record<string, Confirmation>>({})
  const recentMatches = useQuery({
    queryKey: ['jobs', item.folder, 'match'],
    queryFn: () =>
      unwrap(
        api.GET('/api/tagging/jobs', { params: { query: { folder: item.folder, kind: 'match' } } }),
      ),
  })
  const match = useMutation({
    mutationFn: (candidate: Candidate) =>
      unwrap(
        api.POST('/api/tagging/match', {
          body: {
            folder: item.folder,
            source: candidate.source,
            album_id: candidate.album_id,
            lidarr_album_id: item.lidarr_album_id ?? null,
          },
        }),
      ),
    onSuccess: (job, candidate) =>
      setMatchJobs((jobs) => ({ ...jobs, [candidateKey(candidate)]: job })),
    onError: (error) => toast.error(error.message),
  })
  const chosenKey = chosen ? candidateKey(chosen) : undefined
  const earlierMatch = recentMatches.data?.find(
    (j) =>
      j.state === 'completed' &&
      isMatch(j.result) &&
      chosenKey === candidateKey({ source: j.result.source, album_id: j.result.album_id }),
  )
  const matchJob = useJob(chosenKey ? (matchJobs[chosenKey] ?? earlierMatch) : undefined)
  const matchResult = isMatch(matchJob?.result) ? matchJob.result : undefined
  const confirmation = chosenKey ? confirmations[chosenKey] : undefined
  const confirmed = chosen ? applyFields(chosen, confirmation, matchResult?.lidarr_album) : undefined

  // Look for the MusicBrainz equivalent as soon as a candidate from another source is chosen.
  const asked = useRef(new Set<string>())
  const { mutate: startMatch } = match
  useEffect(() => {
    if (!chosen || !chosenKey || !needsConfirmation(chosen) || !recentMatches.isSuccess) return
    if (asked.current.has(chosenKey) || earlierMatch) return
    asked.current.add(chosenKey)
    startMatch(chosen)
  }, [chosen, chosenKey, earlierMatch, recentMatches.isSuccess, startMatch])

  function confirm(next: Confirmation) {
    if (chosenKey) setConfirmations((all) => ({ ...all, [chosenKey]: next }))
  }

  const apply = useMutation({
    mutationFn: ({ candidate, fields }: { candidate: Candidate; fields: ApplyFields }) =>
      unwrap(
        api.POST('/api/tagging/apply', {
          body: {
            folder: item.folder,
            source: candidate.source,
            album_id: candidate.album_id,
            no_musicbrainz_release: false,
            ...fields,
          },
        }),
      ),
    onSuccess: (job) => setApplyJob(job),
    onError: (error) => toast.error(error.message),
  })

  function applyChosen() {
    if (!chosen) return
    if (!confirmed) {
      toast.info('Choose the matching MusicBrainz release first, or say there is none.')
      return
    }
    apply.mutate({ candidate: chosen, fields: confirmed })
  }
  const applied = useJob(applyJob)

  useEffect(() => {
    if (applied?.state === 'completed') {
      toast.success('Tags written')
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
      queryClient.invalidateQueries({ queryKey: ['inbox-item', item.id] })
    } else if (applied?.state === 'failed') {
      toast.error(applied.error ?? 'Applying failed')
    }
  }, [applied?.state, applied?.error, item.id, queryClient])

  const openItems = useQuery({
    queryKey: ['inbox', 'open', null],
    queryFn: () => unwrap(api.GET('/api/inbox', { params: { query: { state: 'open' } } })),
  })
  const nextItem = useMemo(() => {
    const others = (openItems.data ?? []).filter((i) => i.id !== item.id)
    return others.find((i) => i.id > item.id) ?? others[0]
  }, [openItems.data, item.id])

  const skip = useMutation({
    mutationFn: () =>
      unwrap(api.POST('/api/inbox/{item_id}/skip', { params: { path: { item_id: item.id } } })),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['inbox'] })
      goNext()
    },
    onError: (error) => toast.error(error.message),
  })

  function goNext() {
    if (nextItem) navigate({ to: '/albums/$itemId', params: { itemId: String(nextItem.id) } })
    else navigate({ to: '/inbox', search: { state: 'open' } })
  }

  const busy = search.isPending || (!!preview && !isFinished(preview))
  const applying = apply.isPending || (!!applied && !isFinished(applied))

  const releaseKeys = Object.fromEntries(
    ['1', '2', '3', '4', '5', '6', '7', '8', '9'].map((key, index) => [
      key,
      () => {
        const release = matchResult?.matches?.[index]
        if (release) confirm({ kind: 'musicbrainz', releaseId: release.id })
      },
    ]),
  )

  useHotkeys({
    ...releaseKeys,
    0: () => matchResult && confirm({ kind: 'none' }),
    j: () => setSelected((n) => Math.min(n + 1, Math.max(candidates.length - 1, 0))),
    k: () => setSelected((n) => Math.max(n - 1, 0)),
    a: () => {
      if (applying) return
      if (!chosen) {
        toast.info(busy ? 'Still searching. Try again when the candidates are in.' : 'No candidate to apply.')
        return
      }
      applyChosen()
    },
    '/': () => idInput.current?.focus(),
    s: () => !skip.isPending && skip.mutate(),
    n: goNext,
  })

  return (
    <div className="space-y-6">
      <AlbumHeader item={item} onSkip={() => skip.mutate()} onNext={goNext} hasNext={!!nextItem} />

      <SearchPanel
        item={item}
        busy={busy}
        idInput={idInput}
        onSearch={(request) => search.mutate(request)}
      />

      {preview && !isFinished(preview) ? (
        <Card>
          <CardContent className="flex items-center gap-3 py-6 text-sm text-muted-foreground">
            <Loader2Icon className="size-4 animate-spin" />
            {preview.progress?.at(-1) ?? 'Waiting for the tagging worker'}…
          </CardContent>
        </Card>
      ) : preview?.state === 'failed' ? (
        <Alert variant="destructive">
          <AlertTitle>The search failed</AlertTitle>
          <AlertDescription>{preview.error}</AlertDescription>
        </Alert>
      ) : result ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <CandidateList
            result={result}
            selected={selected}
            onSelect={setSelected}
            guess={item.guess_release_id ?? undefined}
          />
          {chosen && (
            <div className="space-y-4">
              <ComparePanel candidate={chosen} result={result} />
              {needsConfirmation(chosen) && (
                <MusicBrainzPanel
                  candidate={chosen}
                  fileCount={result.files.length}
                  job={matchJob}
                  confirmation={confirmation}
                  onConfirm={confirm}
                  onRetry={() => match.mutate(chosen)}
                />
              )}
              <ApplyPanel
                candidate={chosen}
                job={applied}
                applying={applying}
                unconfirmed={
                  confirmed ? undefined : 'Choose the matching MusicBrainz release first, or say there is none.'
                }
                onApply={applyChosen}
              />
            </div>
          )}
        </div>
      ) : (
        <Skeleton className="h-64 w-full" />
      )}
    </div>
  )
}
