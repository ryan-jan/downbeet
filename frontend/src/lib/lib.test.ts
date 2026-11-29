import { describe, expect, it } from 'vitest'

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
