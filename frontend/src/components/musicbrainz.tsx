import { ExternalLinkIcon, Loader2Icon, RotateCcwIcon } from 'lucide-react'
import { useState } from 'react'

import type { Candidate, MatchResult, MusicBrainzRelease, TaggingJob } from '@/api/client'
import { isMatch } from '@/api/client'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { Confirmation } from '@/lib/confirm'
import { describeHow } from '@/lib/confirm'
import { isFinished } from '@/lib/jobs'
import { cn } from '@/lib/utils'

import { Kbd } from './album'

const SUBTLE = 'border-transparent bg-muted text-muted-foreground'
const LIDARR = 'border-transparent bg-violet-100 text-violet-900 dark:bg-violet-950 dark:text-violet-200'
const WARN = 'border-transparent bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'

/**
 * Asks which MusicBrainz release is the same pressing as another source's candidate, or whether
 * there isn't one (ADR 0002). Nothing is preselected, so applying always follows a decision.
 */
export function MusicBrainzPanel({
  candidate,
  fileCount,
  job,
  confirmation,
  onConfirm,
  onRetry,
}: {
  candidate: Candidate
  fileCount: number
  job?: TaggingJob
  confirmation?: Confirmation
  onConfirm: (confirmation: Confirmation) => void
  onRetry: () => void
}) {
  const result = job && isMatch(job.result) ? job.result : undefined

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Matching MusicBrainz release</CardTitle>
        <p className="text-sm text-muted-foreground">
          The files get {candidate.source}'s metadata either way. With a MusicBrainz release they
          also get its IDs, so Lidarr matches them itself.
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        {!job || !isFinished(job) ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2Icon className="size-4 animate-spin" />
            {job?.progress?.at(-1) ?? 'Looking for MusicBrainz releases'}…
          </p>
        ) : job.state === 'failed' ? (
          <Alert variant="destructive">
            <AlertTitle>Couldn't look for MusicBrainz releases</AlertTitle>
            <AlertDescription className="space-y-2">
              <p>{job.error}</p>
              <Button size="sm" variant="outline" onClick={onRetry}>
                <RotateCcwIcon /> Try again
              </Button>
            </AlertDescription>
          </Alert>
        ) : result ? (
          <Choices
            result={result}
            fileCount={fileCount}
            confirmation={confirmation}
            onConfirm={onConfirm}
          />
        ) : null}
      </CardContent>
    </Card>
  )
}

function Choices({
  result,
  fileCount,
  confirmation,
  onConfirm,
}: {
  result: MatchResult
  fileCount: number
  confirmation?: Confirmation
  onConfirm: (confirmation: Confirmation) => void
}) {
  const matches = result.matches ?? []
  const album = result.lidarr_album
  const none = confirmation?.kind === 'none'
  const bridgeTo = confirmation?.kind === 'none' ? confirmation.lidarrReleaseId : undefined
  const ownRelease = confirmation?.kind === 'none' && !!confirmation.ownRelease
  const [showAll, setShowAll] = useState(false)
  const sorted = sortForFiles(album?.releases ?? [], fileCount)
  // Releases with a track per file come first. The rest only on request, since they rarely fit.
  const fitting = sorted.filter(
    (r) => r.selected_in_lidarr || r.track_count === fileCount || r.id === bridgeTo,
  )
  const visible = showAll || fitting.length === 0 ? sorted : fitting
  const hidden = sorted.length - visible.length

  return (
    <div className="space-y-2" role="radiogroup" aria-label="Matching MusicBrainz release">
      {matches.length === 0 && (
        <p className="text-sm text-muted-foreground">
          MusicBrainz has no release linked to this one, or with its barcode or catalogue number.
        </p>
      )}
      {matches.map((release, index) => (
        <Choice
          key={release.id}
          selected={confirmation?.kind === 'musicbrainz' && confirmation.releaseId === release.id}
          onSelect={() => onConfirm({ kind: 'musicbrainz', releaseId: release.id })}
          hotkey={index < 9 ? String(index + 1) : undefined}
        >
          <ReleaseSummary release={release} fileCount={fileCount} />
        </Choice>
      ))}
      <Choice selected={none} onSelect={() => onConfirm({ kind: 'none' })} hotkey="0">
        <p className="font-medium">
          {matches.length ? 'None of these' : 'No MusicBrainz equivalent'}
        </p>
        <p className="text-xs text-muted-foreground">
          The files keep {result.source}'s ID in the MusicBrainz tags.
          {album ? ' Choose how Lidarr should match them below.' : ''}
        </p>
      </Choice>
      {none && album && (
        <div className="space-y-2 border-l-2 pl-3" role="radiogroup" aria-label="Lidarr release">
          <Choice
            selected={ownRelease}
            onSelect={() => onConfirm({ kind: 'none', ownRelease: true })}
          >
            <p className="font-medium">Add it to Lidarr as its own release</p>
            <p className="text-xs text-muted-foreground">
              Lidarr gets {result.source} {result.album_id} as a new release of {album.title}, with
              its tracks as {result.source} lists them, so it shows the pressing the files really
              are. Downbeet won't remove it while Lidarr has files on it.
            </p>
          </Choice>
          <p className="pt-1 text-sm text-muted-foreground">
            Or match the files to one of the releases of {album.title}
            {album.artist ? ` by ${album.artist}` : ''} that Lidarr already has, a different
            pressing.
          </p>
          {visible.map((release) => (
            <Choice
              key={release.id}
              selected={bridgeTo === release.id}
              onSelect={() => onConfirm({ kind: 'none', lidarrReleaseId: release.id })}
            >
              <ReleaseSummary release={release} fileCount={fileCount} />
            </Choice>
          ))}
        </div>
      )}
      {none && album && hidden > 0 && (
        <Button variant="link" size="sm" className="h-auto p-0" onClick={() => setShowAll(true)}>
          Show {hidden} more {hidden === 1 ? 'release' : 'releases'} with a different track count
        </Button>
      )}
      {none && !album && (
        <p className="text-sm text-muted-foreground">
          {result.lidarr_error
            ? `Lidarr couldn't be asked about this album: ${result.lidarr_error}`
            : "Lidarr doesn't have this album, so it won't match the files."}{' '}
          Add a mapping later to bridge them.
        </p>
      )}
    </div>
  )
}

/** Lidarr's selected release first, then those with a track per file, as Lidarr lists them. */
function sortForFiles(releases: MusicBrainzRelease[], fileCount: number): MusicBrainzRelease[] {
  const rank = (r: MusicBrainzRelease) =>
    r.selected_in_lidarr ? 0 : r.track_count === fileCount ? 1 : 2
  return releases.toSorted((a, b) => rank(a) - rank(b))
}

function Choice({
  selected,
  onSelect,
  hotkey,
  children,
}: {
  selected: boolean
  onSelect: () => void
  hotkey?: string
  children: React.ReactNode
}) {
  // A div rather than a button, because it holds a link to MusicBrainz.
  return (
    <div
      role="radio"
      tabIndex={0}
      aria-checked={selected}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onSelect()
        }
      }}
      className={cn(
        'flex w-full cursor-pointer items-start gap-3 rounded-lg border p-3 text-left text-sm transition-colors outline-none hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring',
        selected && 'border-primary bg-muted/60 ring-1 ring-primary',
      )}
    >
      <span
        className={cn(
          'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border',
          selected && 'border-primary',
        )}
      >
        {selected && <span className="size-2 rounded-full bg-primary" />}
      </span>
      <span className="min-w-0 flex-1 space-y-1">{children}</span>
      {hotkey && <Kbd>{hotkey}</Kbd>}
    </div>
  )
}

function ReleaseSummary({ release, fileCount }: { release: MusicBrainzRelease; fileCount: number }) {
  const details = [
    release.date,
    release.country,
    release.media,
    release.label,
    release.catalognum,
    release.barcode,
  ].filter(Boolean)
  const countDiffers = release.track_count != null && release.track_count !== fileCount

  return (
    <>
      <span className="flex flex-wrap items-center gap-1.5">
        {release.how !== 'lidarr' && <Badge className={SUBTLE}>{describeHow(release.how)}</Badge>}
        {release.selected_in_lidarr ? (
          <Badge className={LIDARR}>Lidarr's selected release</Badge>
        ) : (
          release.in_lidarr && release.how !== 'lidarr' && <Badge className={LIDARR}>In Lidarr</Badge>
        )}
        {release.track_count != null && (
          <Badge className={countDiffers ? WARN : SUBTLE}>
            {release.track_count} tracks{countDiffers ? `, ${fileCount} files` : ''}
          </Badge>
        )}
      </span>
      <span className="block truncate font-medium">
        {release.artist ? `${release.artist} – ` : ''}
        {release.title || release.id}
      </span>
      <span className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
        <span className="truncate">{details.join(' · ') || release.id}</span>
        <a
          href={`https://musicbrainz.org/release/${release.id}`}
          target="_blank"
          rel="noreferrer"
          onClick={(event) => event.stopPropagation()}
          className="inline-flex shrink-0 items-center gap-0.5 hover:text-foreground"
        >
          MusicBrainz <ExternalLinkIcon className="size-3" />
        </a>
      </span>
    </>
  )
}
