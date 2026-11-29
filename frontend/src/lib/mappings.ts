import type { MappingOut } from '@/api/client'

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
