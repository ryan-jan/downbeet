import type { Candidate, LidarrAlbum } from '@/api/client'

/**
 * What the user confirmed about a candidate from another source (ADR 0002). Either the
 * MusicBrainz release that's the same pressing, or that MusicBrainz has none. With none, the
 * files can match a Lidarr release the source ID is bridged to, or the release can be added to
 * the Lidarr album as its own (ADR 0004).
 */
export type Confirmation =
  | { kind: 'musicbrainz'; releaseId: string }
  | { kind: 'none'; lidarrReleaseId?: string; ownRelease?: boolean }

/** Identifies a candidate across searches, since its index changes. */
export function candidateKey(candidate: Pick<Candidate, 'source' | 'album_id'>): string {
  return `${candidate.source}:${candidate.album_id}`
}

export function needsConfirmation(candidate: Pick<Candidate, 'source'>): boolean {
  return candidate.source !== 'MusicBrainz'
}

export type ApplyFields = {
  musicbrainz_release_id?: string
  no_musicbrainz_release?: boolean
  lidarr_album_id?: number
  lidarr_release_id?: string
  extra_release?: boolean
}

/**
 * The confirmation fields of an apply request, or undefined while a candidate that needs
 * confirming hasn't been confirmed, so the caller can't apply it by accident.
 */
export function applyFields(
  candidate: Pick<Candidate, 'source'>,
  confirmation: Confirmation | undefined,
  lidarrAlbum?: Pick<LidarrAlbum, 'lidarr_album_id'> | null,
): ApplyFields | undefined {
  if (!needsConfirmation(candidate)) return {}
  if (!confirmation) return undefined
  if (confirmation.kind === 'musicbrainz') return { musicbrainz_release_id: confirmation.releaseId }
  if (confirmation.ownRelease && lidarrAlbum) {
    return {
      no_musicbrainz_release: true,
      lidarr_album_id: lidarrAlbum.lidarr_album_id,
      extra_release: true,
    }
  }
  if (confirmation.lidarrReleaseId && lidarrAlbum) {
    return {
      no_musicbrainz_release: true,
      lidarr_album_id: lidarrAlbum.lidarr_album_id,
      lidarr_release_id: confirmation.lidarrReleaseId,
    }
  }
  return { no_musicbrainz_release: true }
}

const HOW: Record<string, string> = {
  link: 'Linked from Discogs',
  barcode: 'Same barcode',
  catalogue_number: 'Same catalogue number',
  lidarr: 'In Lidarr',
}

export function describeHow(how: string): string {
  return HOW[how] ?? how
}
