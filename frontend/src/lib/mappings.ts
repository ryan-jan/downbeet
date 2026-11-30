import type { ExtraRelease, MappingOut } from '@/api/client'

export const ORIGIN_LABELS: Record<string, string> = {
  backfill: 'Backfill',
  proposal: 'Accepted proposal',
  ui: 'Tagged in Downbeet',
  manual: 'Added by hand',
}

type Filterable = Pick<MappingOut, 'source_id' | 'release_id' | 'album_id' | 'artist_id' | 'origin'>

/** Mappings whose source ID or any MusicBrainz ID contains `text`, from `origin` if given. */
export function filterMappings<M extends Filterable>(mappings: M[], text: string, origin?: string): M[] {
  const needle = text.trim().toLowerCase()
  return mappings.filter(
    (m) =>
      (!origin || m.origin === origin) &&
      (!needle ||
        [m.source_id, m.release_id, m.album_id, m.artist_id].some((v) => v.toLowerCase().includes(needle))),
  )
}

type Describable = {
  release: Pick<ExtraRelease['release'], 'Title' | 'Country' | 'ReleaseDate' | 'TrackCount'> & {
    Media: { Position: number; Format?: string }[]
  }
}

/** One line about an extra release, such as "Dummy · 2014-08 · United Kingdom · Vinyl · 10 tracks". */
export function describeExtraRelease({ release }: Describable): string {
  const formats = [...new Set(release.Media.map((m) => m.Format).filter(Boolean))]
  return [
    release.Title,
    release.ReleaseDate,
    release.Country?.join(', '),
    formats.join(', '),
    `${release.TrackCount} ${release.TrackCount === 1 ? 'track' : 'tracks'}`,
  ]
    .filter(Boolean)
    .join(' · ')
}
