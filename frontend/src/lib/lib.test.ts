import { describe, expect, it } from 'vitest'

import type { MappingOut } from '@/api/client'

import { applyFields, candidateKey } from './confirm'
import { describeExtraRelease } from './mappings'
import { describeReleaseTag, sourceFilter } from './library'
import { filterMappings } from './mappings'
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

  it('adds the release to the Lidarr album as its own when chosen', () => {
    const own = { kind: 'none', ownRelease: true } as const
    expect(applyFields(discogs, own, album)).toEqual({
      no_musicbrainz_release: true,
      lidarr_album_id: 7,
      extra_release: true,
    })
    // Never alongside a Lidarr release to match, which the API would refuse.
    expect(applyFields(discogs, own, album)).not.toHaveProperty('lidarr_release_id')
  })

  it("can't add a release of its own without a Lidarr album", () => {
    expect(applyFields(discogs, { kind: 'none', ownRelease: true }, null)).toEqual({
      no_musicbrainz_release: true,
    })
  })

  it('keys candidates by source and ID', () => {
    expect(candidateKey({ source: 'Discogs', album_id: '3064618' })).toBe('Discogs:3064618')
  })
})

describe('library', () => {
  const japan = 'e9a123bd-711f-4e19-a06f-5aff5330daa8'
  const album = { release_id: japan, release_tag: null, source_tag: null, read_error: null }

  it('maps the tagged-from filter to the API', () => {
    expect(sourceFilter(undefined)).toBeUndefined()
    expect(sourceFilter('other')).toBe(true)
    expect(sourceFilter('musicbrainz')).toBe(false)
  })

  it('describes release tags', () => {
    expect(describeReleaseTag(album).label).toBe('No release ID')
    expect(describeReleaseTag({ ...album, release_tag: japan }).label).toBe('MusicBrainz')
    expect(describeReleaseTag({ ...album, release_tag: japan.toUpperCase() }).label).toBe('MusicBrainz')
    expect(
      describeReleaseTag({ ...album, release_tag: '00163fb1-5ab7-4fec-b0dd-a915e2722340' }).label,
    ).toBe('Another MusicBrainz release')
    expect(describeReleaseTag({ ...album, release_tag: '3064618' }).label).toBe('Discogs or other 3064618')
    expect(describeReleaseTag({ ...album, release_tag: japan, source_tag: '3064618' }).label).toBe(
      'MusicBrainz, Discogs 3064618',
    )
    expect(describeReleaseTag({ ...album, read_error: 'OSError' }).tone).toBe('warn')
  })
})

describe('filterMappings', () => {
  const mapping = (source_id: string, origin: MappingOut['origin']) => ({
    source_id,
    origin,
    release_id: 'e9a123bd-711f-4e19-a06f-5aff5330daa8',
    album_id: '48140466-cff6-3222-bd55-63c27e43190d',
    artist_id: '8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11',
  })
  const all = [mapping('3064618', 'backfill'), mapping('1234', 'ui')]

  it('matches source IDs and MusicBrainz IDs, by origin', () => {
    expect(filterMappings(all, '').length).toBe(2)
    expect(filterMappings(all, '306').map((m) => m.source_id)).toEqual(['3064618'])
    expect(filterMappings(all, '48140466').length).toBe(2)
    expect(filterMappings(all, '', 'ui').map((m) => m.source_id)).toEqual(['1234'])
  })
})

describe('describeExtraRelease', () => {
  it('sums a release up in one line', () => {
    const release = {
      Title: 'Dummy',
      ReleaseDate: '2014-08',
      Country: ['United Kingdom'],
      Media: [{ Position: 1, Format: 'Vinyl' }],
      TrackCount: 10,
    }
    expect(describeExtraRelease({ release })).toBe(
      'Dummy · 2014-08 · United Kingdom · Vinyl · 10 tracks',
    )
  })

  it('leaves out what the source lacks', () => {
    const release = { Title: 'Dummy', Country: [], Media: [{ Position: 1 }], TrackCount: 1 }
    expect(describeExtraRelease({ release })).toBe('Dummy · 1 track')
  })
})
