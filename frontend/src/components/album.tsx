import { Link } from '@tanstack/react-router'
import {
  ArrowLeftIcon,
  CheckIcon,
  ExternalLinkIcon,
  SearchIcon,
  SkipForwardIcon,
  SparklesIcon,
  StepForwardIcon,
} from 'lucide-react'
import { useState } from 'react'

import type { Candidate, InboxItem, PreviewResult, TaggingJob } from '@/api/client'
import { isApply } from '@/api/client'
import { CandidateSourceBadge, SourceBadge, StateBadge } from '@/components/badges'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { formatLength, lengthsDiffer, shortFolder, titleChange } from '@/lib/compare'
import { parseReleaseId } from '@/lib/ids'
import { cn } from '@/lib/utils'

export type SearchRequest = { artist?: string; album?: string; source_ids?: string[] }

export function AlbumHeader({
  item,
  onSkip,
  onNext,
  hasNext,
}: {
  item: InboxItem
  onSkip: () => void
  onNext: () => void
  hasNext: boolean
}) {
  return (
    <div className="space-y-3">
      <Link
        to="/inbox"
        search={{ state: 'open' }}
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeftIcon className="size-4" /> Inbox
      </Link>
      <div className="flex flex-wrap items-start gap-3">
        <div className="mr-auto min-w-0">
          <h1 className="truncate text-xl font-semibold">
            {item.album_title ?? shortFolder(item.folder, 1)}
          </h1>
          <p className="truncate text-sm text-muted-foreground">{item.folder}</p>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <StateBadge state={item.state} />
            {item.sources?.map((s) => <SourceBadge key={s} source={s} />)}
            {item.lidarr_album_url && (
              <a
                href={item.lidarr_album_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
              >
                In Lidarr <ExternalLinkIcon className="size-3.5" />
              </a>
            )}
          </div>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" onClick={onSkip}>
            <SkipForwardIcon /> Skip <Kbd>s</Kbd>
          </Button>
          <Button variant="outline" onClick={onNext} disabled={!hasNext}>
            <StepForwardIcon /> Next <Kbd>n</Kbd>
          </Button>
        </div>
      </div>
    </div>
  )
}

export function SearchPanel({
  item,
  busy,
  idInput,
  onSearch,
}: {
  item: InboxItem
  busy: boolean
  idInput: React.RefObject<HTMLInputElement | null>
  onSearch: (request: SearchRequest) => void
}) {
  const [artist, setArtist] = useState(item.artist_name ?? '')
  const [album, setAlbum] = useState(item.album_title ?? '')
  const [releaseId, setReleaseId] = useState('')
  const parsed = parseReleaseId(releaseId)

  return (
    <Card>
      <CardContent className="grid gap-4 pt-6 md:grid-cols-2">
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault()
            onSearch({ artist, album })
          }}
        >
          <Label>Search again by artist and album</Label>
          <div className="flex gap-2">
            <Input value={artist} onChange={(e) => setArtist(e.target.value)} placeholder="Artist" />
            <Input value={album} onChange={(e) => setAlbum(e.target.value)} placeholder="Album" />
            <Button type="submit" variant="secondary" disabled={busy || !artist || !album}>
              <SearchIcon />
            </Button>
          </div>
        </form>
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault()
            if (parsed) onSearch({ source_ids: [parsed] })
          }}
        >
          <Label htmlFor="release-id">
            Or by release ID or URL <Kbd>/</Kbd>
          </Label>
          <div className="flex gap-2">
            <Input
              id="release-id"
              ref={idInput}
              value={releaseId}
              onChange={(e) => setReleaseId(e.target.value)}
              placeholder="https://www.discogs.com/release/3064618"
              aria-invalid={!!releaseId && !parsed}
            />
            <Button type="submit" variant="secondary" disabled={busy || !parsed}>
              <SearchIcon />
            </Button>
          </div>
          {item.guess_release_id && (
            <Button
              type="button"
              variant="link"
              className="h-auto p-0 text-xs"
              disabled={busy}
              onClick={() => onSearch({ source_ids: [item.guess_release_id as string] })}
            >
              <SparklesIcon className="size-3" /> Search by Lidarr's guess
            </Button>
          )}
        </form>
      </CardContent>
    </Card>
  )
}

export function CandidateList({
  result,
  selected,
  onSelect,
  guess,
}: {
  result: PreviewResult
  selected: number
  onSelect: (index: number) => void
  guess?: string
}) {
  if (result.candidates.length === 0) {
    return (
      <Alert>
        <AlertTitle>No candidates</AlertTitle>
        <AlertDescription>
          Try searching again, or paste a release ID from Discogs or MusicBrainz.
        </AlertDescription>
      </Alert>
    )
  }
  return (
    <div className="space-y-2">
      <h2 className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
        {result.candidates.length} candidates
        <span className="hidden sm:inline">
          · <Kbd>j</Kbd> <Kbd>k</Kbd> to choose
        </span>
      </h2>
      <ul className="space-y-2">
        {result.candidates.map((c, index) => (
          <li key={`${c.source}-${c.album_id}`}>
            <button
              type="button"
              onClick={() => onSelect(index)}
              className={cn(
                'flex w-full gap-3 rounded-xl border p-3 text-left transition-colors hover:bg-muted/50',
                index === selected && 'border-primary bg-muted/60 ring-1 ring-primary',
              )}
            >
              <Artwork url={c.artwork_url} />
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <CandidateSourceBadge source={c.source} />
                  <Badge variant="outline">{Math.round((1 - c.distance) * 100)}%</Badge>
                  {guess && c.album_id === guess && (
                    <Badge className="border-transparent bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200">
                      Lidarr's guess
                    </Badge>
                  )}
                </div>
                <p className="truncate font-medium">
                  {c.artist} – {c.album}
                </p>
                <p className="truncate text-xs text-muted-foreground">
                  {[c.year, c.country, c.media, c.label, c.catalognum].filter(Boolean).join(' · ')}
                </p>
              </div>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Artwork({ url }: { url?: string | null }) {
  const [failed, setFailed] = useState(false)
  if (!url || failed) return <div className="size-14 shrink-0 rounded-md bg-muted" />
  return (
    <img
      src={url}
      alt=""
      loading="lazy"
      onError={() => setFailed(true)}
      className="size-14 shrink-0 rounded-md object-cover"
    />
  )
}

export function ComparePanel({ candidate, result }: { candidate: Candidate; result: PreviewResult }) {
  const tracks = candidate.tracks ?? []
  const changes = tracks.map((t) => titleChange(t.current_title, t.new_title))
  const renamed = changes.filter((c) => c === 'major').length
  const restyled = changes.filter((c) => c === 'minor').length
  const renumbered = tracks.filter((t) => t.current_track !== t.new_track).length
  const summary = [
    `${result.files.length} files`,
    renamed && `${renamed} renamed`,
    restyled && `${restyled} recapitalised or repunctuated`,
    renumbered && `${renumbered} renumbered`,
    !renamed && !restyled && !renumbered && 'no title or number changes',
  ].filter(Boolean)

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">
          {candidate.artist} – {candidate.album}
        </CardTitle>
        <p className="text-sm text-muted-foreground">
          {summary.join(' · ')} · {candidate.source} {candidate.album_id}
        </p>
      </CardHeader>
      <CardContent className="overflow-x-auto px-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10 pl-6">#</TableHead>
              <TableHead>Now</TableHead>
              <TableHead>Becomes</TableHead>
              <TableHead className="pr-6 text-right">Length</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {tracks.map((t) => {
              const change = titleChange(t.current_title, t.new_title)
              const numberChanges = t.current_track !== t.new_track
              const lengthOff = lengthsDiffer(t.file_length, t.track_length)
              return (
                <TableRow key={t.file}>
                  <TableCell className={cn('pl-6 tabular-nums', numberChanges && 'text-amber-600 dark:text-amber-400')}>
                    {t.new_track ?? '–'}
                  </TableCell>
                  <TableCell className="max-w-48 truncate text-muted-foreground" title={t.file}>
                    {t.current_title ?? t.file}
                  </TableCell>
                  <TableCell
                    className={cn(
                      'max-w-56 truncate',
                      change === 'major' && 'font-medium text-amber-700 dark:text-amber-300',
                      change === 'minor' &&
                        'underline decoration-amber-500/60 decoration-dotted underline-offset-4',
                    )}
                    title={change === 'minor' ? 'Only capitalisation or punctuation changes' : undefined}
                  >
                    {t.new_title}
                  </TableCell>
                  <TableCell
                    className={cn(
                      'pr-6 text-right tabular-nums',
                      lengthOff && 'font-medium text-destructive',
                    )}
                    title={`File ${formatLength(t.file_length)}, release ${formatLength(t.track_length)}`}
                  >
                    {formatLength(t.track_length)}
                  </TableCell>
                </TableRow>
              )
            })}
            {candidate.unmatched_files?.map((file) => (
              <TableRow key={`unmatched-${file}`} className="bg-destructive/5">
                <TableCell className="pl-6">–</TableCell>
                <TableCell className="text-destructive" colSpan={3}>
                  {file} has no track on this release
                </TableCell>
              </TableRow>
            ))}
            {candidate.missing_tracks?.map((title) => (
              <TableRow key={`missing-${title}`} className="bg-amber-500/5">
                <TableCell className="pl-6">–</TableCell>
                <TableCell className="text-amber-700 dark:text-amber-300" colSpan={3}>
                  No file for “{title}”
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  )
}

export function ApplyPanel({
  candidate,
  job,
  applying,
  unconfirmed,
  onApply,
}: {
  candidate: Candidate
  job?: TaggingJob
  applying: boolean
  /** Why the candidate can't be applied yet, when it needs a MusicBrainz decision first. */
  unconfirmed?: string
  onApply: () => void
}) {
  const done = job?.progress?.length ?? 0
  const outcome = job && isApply(job.result) ? job.result : undefined
  // Rough, since MusicBrainz IDs and Lidarr each add steps. Enough to show it moving.
  const steps = 5

  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        {applying ? (
          <div className="space-y-2">
            <Progress value={Math.min(done / steps, 1) * 100} />
            <p className="text-sm text-muted-foreground">{job?.progress?.at(-1) ?? 'Starting'}…</p>
          </div>
        ) : outcome ? (
          <Alert>
            <CheckIcon />
            <AlertTitle>Tagged as {outcome.album}</AlertTitle>
            <AlertDescription className="space-y-1">
              <p>
                {outcome.musicbrainz_release_id
                  ? `MusicBrainz release ${outcome.musicbrainz_release_id}`
                  : `${outcome.source} release ${outcome.mb_albumid} in the MusicBrainz tags`}
                {outcome.source_release_tag
                  ? ` · ${outcome.source} ID kept in ${outcome.source_release_tag}`
                  : ''}
                {outcome.genres?.length ? ` · ${outcome.genres.join(', ')}` : ''}
                {outcome.new_files?.length ? ` · added ${outcome.new_files.join(', ')}` : ''}
              </p>
              {job?.notes?.map((note) => <p key={note}>{note}</p>)}
            </AlertDescription>
          </Alert>
        ) : job?.state === 'failed' ? (
          <Alert variant="destructive">
            <AlertTitle>Applying failed</AlertTitle>
            <AlertDescription>{job.error}</AlertDescription>
          </Alert>
        ) : null}
        {unconfirmed && !applying && <p className="text-sm text-muted-foreground">{unconfirmed}</p>}
        <Button onClick={onApply} disabled={applying || !!unconfirmed} className="w-full sm:w-auto">
          <CheckIcon /> Apply {candidate.source} release <Kbd>a</Kbd>
        </Button>
      </CardContent>
    </Card>
  )
}

export function Kbd({ children }: { children: React.ReactNode }) {
  return (
    <kbd className="pointer-events-none hidden rounded border bg-muted px-1 font-mono text-[0.7rem] text-muted-foreground sm:inline">
      {children}
    </kbd>
  )
}
