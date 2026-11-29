const MBID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i

/**
 * A release ID from whatever was pasted: a bare ID, or a Discogs or MusicBrainz release URL.
 * Returns undefined for anything else, so the user can be told rather than searching for junk.
 */
export function parseReleaseId(input: string): string | undefined {
  const text = input.trim()
  if (!text) return undefined
  const discogs = text.match(/discogs\.com\/(?:[^/]+\/)?release\/(\d+)/i)
  if (discogs) return discogs[1]
  const uuid = text.match(MBID)
  if (uuid) return uuid[0].toLowerCase()
  if (/^\d+$/.test(text)) return text
  // Other sources' IDs, such as Deezer or Bandcamp, pass through as typed.
  if (!/\s/.test(text) && !text.includes('://')) return text
  return undefined
}
