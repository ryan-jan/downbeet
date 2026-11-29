/** Seconds a track length can differ by before the compare view flags it. */
export const LENGTH_TOLERANCE = 5

export type TitleChange = 'none' | 'minor' | 'major'

/**
 * How much a title changes. "minor" means only capitalisation, punctuation or spacing, which
 * matters for tags but shouldn't look like a different track.
 */
export function titleChange(
  from: string | null | undefined,
  to: string | null | undefined,
): TitleChange {
  if ((from ?? '') === (to ?? '')) return 'none'
  const norm = (s: string | null | undefined) =>
    (s ?? '')
      .toLowerCase()
      .normalize('NFKD')
      .replace(/[^\p{L}\p{N}]+/gu, '')
  return norm(from) === norm(to) ? 'minor' : 'major'
}

export function lengthsDiffer(a: number | null | undefined, b: number | null | undefined): boolean {
  if (a == null || b == null) return false
  return Math.abs(a - b) > LENGTH_TOLERANCE
}

export function formatLength(seconds: number | null | undefined): string {
  if (seconds == null) return '–'
  const total = Math.round(seconds)
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/** The last parts of a path, which say more than the whole thing on a small screen. */
export function shortFolder(folder: string, parts = 2): string {
  return folder.split('/').filter(Boolean).slice(-parts).join(' / ')
}
