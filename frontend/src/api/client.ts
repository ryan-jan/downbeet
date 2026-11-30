import createClient from 'openapi-fetch'

import type { components, paths } from './schema'

// Same origin: FastAPI serves the UI, and Vite proxies the API in development.
export const api = createClient<paths>({ baseUrl: '' })

/** Fired when the server says the session has gone, so the UI can show the sign-in screen. */
export const SIGNED_OUT = 'downbeet:signed-out'

api.use({
  onResponse({ request, response }) {
    // The auth endpoints answer 401 for a wrong password, which isn't being signed out.
    if (response.status === 401 && !new URL(request.url).pathname.startsWith('/api/auth/')) {
      window.dispatchEvent(new Event(SIGNED_OUT))
    }
    return response
  },
})

type Schemas = components['schemas']
export type InboxItem = Schemas['InboxItemOut']
export type InboxState = Schemas['InboxState']
export type InboxSource = Schemas['InboxSource']
export type TaggingJob = Schemas['TaggingJob']
export type PreviewResult = Schemas['PreviewResult']
export type ApplyResult = Schemas['ApplyResult']
export type MatchResult = Schemas['MatchResult']
export type MusicBrainzRelease = Schemas['MusicBrainzRelease']
export type LidarrAlbum = Schemas['LidarrAlbum']
export type LibraryAlbum = Schemas['LibraryAlbum']
export type Proposal = Schemas['ProposalOut']
export type MappingOut = Schemas['MappingOut']
export type ExtraRelease = Schemas['ExtraReleaseOut']
export type Candidate = Schemas['Candidate']
export type TrackChange = Schemas['TrackChange']
export type FileTags = Schemas['FileTags']
export type Health = Schemas['Health']
export type AuthStatus = Schemas['AuthStatus']
export type User = Schemas['User']
export type ApiToken = Schemas['ApiToken']

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

/** FastAPI's error detail, which is a string or a list of validation errors. */
function describe(error: unknown): string | undefined {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = (error as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      return detail
        .map((e) => (e && typeof e === 'object' && 'msg' in e ? String(e.msg) : String(e)))
        .join('; ')
    }
  }
  return undefined
}

/** The response data, or an ApiError carrying the server's reason. */
export async function unwrap<T>(
  request: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await request
  if (error !== undefined || !response.ok) {
    throw new ApiError(describe(error) ?? response.statusText, response.status)
  }
  return data as T
}

export function isPreview(result: TaggingJob['result']): result is PreviewResult {
  return !!result && 'candidates' in result
}

export function isApply(result: TaggingJob['result']): result is ApplyResult {
  return !!result && 'mb_albumid' in result
}

export function isMatch(result: TaggingJob['result']): result is MatchResult {
  return !!result && 'matches' in result
}
