import { describe, expect, it } from 'vitest'

import { applyFields, candidateKey } from './confirm'
import { formatLength, lengthsDiffer, shortFolder, titleChange } from './compare'
import { parseReleaseId } from './ids'

describe('parseReleaseId', () => {
  it.each([
    ['3064618', '3064618'],
    ['https://www.discogs.com/release/3064618-Portishead-Dummy', '3064618'],
    ['https://www.discogs.com/fr/release/3064618', '3064618'],
    ['https://musicbrainz.org/release/E9A123BD-711F-4E19-A06F-5AFF5330DAA8', 'e9a123bd-711f-4e19-a06f-5aff5330daa8'],
    ['  e9a123bd-711f-4e19-a06f-5aff5330daa8  ', 'e9a123bd-711f-4e19-a06f-5aff5330daa8'],
    ['abc123', 'abc123'],
  ])('reads %s', (input, expected) => {
    expect(parseReleaseId(input)).toBe(expected)
  })

  it.each(['', '   ', 'two words', 'https://example.com/whatever'])('refuses %j', (input) => {
    expect(parseReleaseId(input)).toBeUndefined()
  })
})

describe('titleChange', () => {
  it('spots no change, a cosmetic one and a real one', () => {
    expect(titleChange('Glory Box', 'Glory Box')).toBe('none')
    expect(titleChange("It's a Fire", "It's A Fire")).toBe('minor')
    expect(titleChange('Track 1', 'Mysterons')).toBe('major')
    expect(titleChange(null, 'Mysterons')).toBe('major')
  })
})

describe('lengths and folders', () => {
  it('flags lengths more than five seconds apart', () => {
    expect(lengthsDiffer(306.2, 309)).toBe(false)
    expect(lengthsDiffer(306.2, 320)).toBe(true)
    expect(lengthsDiffer(null, 320)).toBe(false)
  })

  it('formats lengths and shortens folders', () => {
    expect(formatLength(306.2)).toBe('5:06')
    expect(formatLength(null)).toBe('–')
    expect(shortFolder('/music/Portishead/Dummy/')).toBe('Portishead / Dummy')
  })
})

describe('applyFields', () => {
  const discogs = { source: 'Discogs' }
  const album = { lidarr_album_id: 7 }
  const mbid = 'e9a123bd-711f-4e19-a06f-5aff5330daa8'

  it('needs nothing for a MusicBrainz release', () => {
    expect(applyFields({ source: 'MusicBrainz' }, undefined)).toEqual({})
  })

  it('refuses another source until confirmed', () => {
    expect(applyFields(discogs, undefined, album)).toBeUndefined()
  })

  it('sends the confirmed MusicBrainz release', () => {
    expect(applyFields(discogs, { kind: 'musicbrainz', releaseId: mbid })).toEqual({
      musicbrainz_release_id: mbid,
    })
  })

  it('bridges to a Lidarr release only when there is a Lidarr album', () => {
    const none = { kind: 'none', lidarrReleaseId: mbid } as const
    expect(applyFields(discogs, none, album)).toEqual({
      no_musicbrainz_release: true,
      lidarr_album_id: 7,
      lidarr_release_id: mbid,
    })
    expect(applyFields(discogs, none, null)).toEqual({ no_musicbrainz_release: true })
    expect(applyFields(discogs, { kind: 'none' }, album)).toEqual({ no_musicbrainz_release: true })
  })

  it('keys candidates by source and ID', () => {
    expect(candidateKey({ source: 'Discogs', album_id: '3064618' })).toBe('Discogs:3064618')
  })
})
