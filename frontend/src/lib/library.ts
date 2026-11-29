import type { LibraryAlbum } from '@/api/client'

export const PAGE_SIZE = 100

/** The library's "tagged from" filter, as the URL holds it. */
export type TaggedFrom = 'musicbrainz' | 'other'

export function sourceFilter(from: TaggedFrom | undefined): boolean | undefined {
  return from === undefined ? undefined : from === 'other'
}

const MBID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

type Tagged = Pick<LibraryAlbum, 'release_tag' | 'source_tag' | 'release_id' | 'read_error'>

/** What an album's release tag says about how it was tagged, in a few words. */
export function describeReleaseTag(album: Tagged): {
  label: string
  detail?: string
  tone: 'plain' | 'warn'
} {
  if (album.read_error) return { label: "Couldn't read", detail: album.read_error, tone: 'warn' }
  const tag = album.release_tag
  if (album.source_tag) {
    return { label: `MusicBrainz, Discogs ${album.source_tag}`, detail: tag ?? undefined, tone: 'plain' }
  }
  if (!tag) return { label: 'No release ID', tone: 'plain' }
  if (!MBID.test(tag)) return { label: `Discogs or other ${tag}`, detail: tag, tone: 'plain' }
  if (album.release_id && tag.toLowerCase() !== album.release_id.toLowerCase()) {
    return { label: 'Another MusicBrainz release', detail: tag, tone: 'plain' }
  }
  return { label: 'MusicBrainz', detail: tag, tone: 'plain' }
}
