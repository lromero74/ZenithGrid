/**
 * Tests for voices constants module
 *
 * Verifies containsAdultContent detection, VOICE_CYCLE_IDS composition,
 * CHILD_VOICE_IDS identification, TTS_VOICES data integrity,
 * and TTS_VOICES_BY_ID lookup.
 */

import { describe, test, expect } from 'vitest'
import {
  TTS_VOICES,
  TTS_VOICES_BY_ID,
  TTS_VOICE_ENGINES,
  LOCAL_TTS_VOICES,
  VOICE_CYCLE_IDS,
  CHILD_VOICE_IDS,
  ENGLISH_ARTICLE_VOICES,
  ADULT_CONTENT_KEYWORDS,
  containsAdultContent,
  isEnglishCapableEngine,
  isEnglishCapableVoiceId,
  isLocalVoiceId,
  resolveEnglishArticleVoice,
  sanitizeVoiceCache,
  articlePickerVoices,
  cycleIdsForSubscriptions,
} from './voices'

describe('TTS_VOICES data integrity', () => {
  test('has at least 70 voices', () => {
    expect(TTS_VOICES.length).toBeGreaterThanOrEqual(70)
  })

  test('every voice has required fields', () => {
    for (const voice of TTS_VOICES) {
      expect(voice.id).toBeTruthy()
      expect(voice.name).toBeTruthy()
      expect(['Female', 'Male']).toContain(voice.gender)
      expect(voice.locale).toBeTruthy()
    }
  })

  test('all voice IDs are unique', () => {
    const ids = TTS_VOICES.map(v => v.id)
    const uniqueIds = new Set(ids)
    expect(uniqueIds.size).toBe(ids.length)
  })

  test('includes voices from multiple locales', () => {
    const locales = new Set(TTS_VOICES.map(v => v.locale))
    expect(locales.size).toBeGreaterThanOrEqual(10)
    expect(locales.has('US')).toBe(true)
    expect(locales.has('UK')).toBe(true)
    expect(locales.has('AU')).toBe(true)
    expect(locales.has('MX')).toBe(true)
    expect(locales.has('FR')).toBe(true)
    expect(locales.has('JP')).toBe(true)
  })

  test('includes curated global news voices', () => {
    expect(TTS_VOICES_BY_ID['emma-multi']?.desc).toContain('Higher-fidelity')
    expect(TTS_VOICES_BY_ID['neerja-expressive']?.locale).toBe('IN')
    expect(TTS_VOICES_BY_ID['vivienne']?.locale).toBe('FR')
    expect(TTS_VOICES_BY_ID['xiaoxiao']?.style).toBe('News')
  })

  test('includes both male and female voices', () => {
    const females = TTS_VOICES.filter(v => v.gender === 'Female')
    const males = TTS_VOICES.filter(v => v.gender === 'Male')
    expect(females.length).toBeGreaterThan(0)
    expect(males.length).toBeGreaterThan(0)
  })
})

describe('TTS_VOICES_BY_ID lookup', () => {
  test('maps every voice by its ID', () => {
    expect(Object.keys(TTS_VOICES_BY_ID).length).toBe(
      TTS_VOICES.length + LOCAL_TTS_VOICES.length,
    )
    for (const voice of [...TTS_VOICES, ...LOCAL_TTS_VOICES]) {
      expect(TTS_VOICES_BY_ID[voice.id]).toBe(voice)
    }
  })

  test('returns correct voice by ID', () => {
    const aria = TTS_VOICES_BY_ID['aria']
    expect(aria).toBeDefined()
    expect(aria.name).toBe('Aria')
    expect(aria.gender).toBe('Female')
    expect(aria.locale).toBe('US')
  })

  test('returns undefined for nonexistent ID', () => {
    expect(TTS_VOICES_BY_ID['nonexistent']).toBeUndefined()
  })
})

describe('English-capable engine metric', () => {
  test('every catalog voice has an engine name', () => {
    for (const voice of TTS_VOICES) {
      expect(TTS_VOICE_ENGINES[voice.id]).toBeTruthy()
    }
  })

  test('en-* and MultilingualNeural engines are English-capable', () => {
    expect(isEnglishCapableEngine('en-US-AriaNeural')).toBe(true)
    expect(isEnglishCapableEngine('en-IN-NeerjaNeural')).toBe(true)
    expect(isEnglishCapableEngine('en-HK-YanNeural')).toBe(true)
    expect(isEnglishCapableEngine('fr-FR-VivienneMultilingualNeural')).toBe(true)
    expect(isEnglishCapableEngine('ko-KR-HyunsuMultilingualNeural')).toBe(true)
  })

  test('language-specific Neural engines are not English-capable', () => {
    expect(isEnglishCapableEngine('ja-JP-NanamiNeural')).toBe(false)
    expect(isEnglishCapableEngine('zh-CN-XiaoxiaoNeural')).toBe(false)
    expect(isEnglishCapableEngine('ko-KR-SunHiNeural')).toBe(false)
    expect(isEnglishCapableEngine('es-MX-DaliaNeural')).toBe(false)
    expect(isEnglishCapableEngine('ar-SA-ZariyahNeural')).toBe(false)
    expect(isEnglishCapableEngine('hi-IN-SwaraNeural')).toBe(false)
  })

  test('voice IDs follow the engine metric', () => {
    expect(isEnglishCapableVoiceId('neerja')).toBe(true)
    expect(isEnglishCapableVoiceId('nanami')).toBe(false)
    expect(isEnglishCapableVoiceId('xiaoxiao')).toBe(false)
    expect(isEnglishCapableVoiceId('hyunsu')).toBe(true)
  })
})

describe('resolveEnglishArticleVoice', () => {
  test('keeps an English-capable preferred voice, including resume overrides', () => {
    expect(resolveEnglishArticleVoice('neerja', 0, true)).toBe('neerja')
    expect(resolveEnglishArticleVoice('aria', 3, false)).toBe('aria')
  })

  test('replaces a native-language resume voice when cycling', () => {
    const resolved = resolveEnglishArticleVoice('nanami', 0, true)
    expect(resolved).toBe(VOICE_CYCLE_IDS[0])
    expect(isEnglishCapableVoiceId(resolved!)).toBe(true)
  })

  test('replaces a native-language resume voice with aria when cycling is off', () => {
    expect(resolveEnglishArticleVoice('xiaoxiao', 2, false)).toBe('aria')
  })

  test('uses the cycle slot when no preferred voice is given and cycling is on', () => {
    expect(resolveEnglishArticleVoice(undefined, 1, true)).toBe(VOICE_CYCLE_IDS[1])
  })

  test('leaves voice unset when cycling is off and nothing was preferred', () => {
    expect(resolveEnglishArticleVoice(undefined, 0, false)).toBeUndefined()
  })

  test('uses a caller-supplied cycle list', () => {
    expect(resolveEnglishArticleVoice(undefined, 1, true, ['aria', 'neerja'])).toBe('neerja')
  })
})

describe('sanitizeVoiceCache', () => {
  test('drops native-language Neural ids and keeps English-capable ones', () => {
    expect(sanitizeVoiceCache({
      '/a': 'aria',
      '/b': 'nanami',
      '/c': 'neerja',
      '/d': 'xiaoxiao',
    })).toEqual({ '/a': 'aria', '/c': 'neerja' })
  })

  test('returns an empty object for an empty cache', () => {
    expect(sanitizeVoiceCache({})).toEqual({})
  })
})

describe('articlePickerVoices', () => {
  test('hides child voices unless they are explicitly requested', () => {
    const adult = articlePickerVoices(false)
    expect(adult.some(v => v.id === 'ana')).toBe(false)
    expect(adult.some(v => v.id === 'aria')).toBe(true)
    expect(articlePickerVoices(true).some(v => v.id === 'ana')).toBe(true)
  })
})

describe('on-device Kokoro voices', () => {
  test('curates six American English voices under the local: namespace', () => {
    expect(LOCAL_TTS_VOICES.map(v => v.id)).toEqual([
      'local:af_heart',
      'local:af_bella',
      'local:af_sarah',
      'local:am_fenrir',
      'local:am_michael',
      'local:am_puck',
    ])
    const genders = LOCAL_TTS_VOICES.map(v => v.gender).sort()
    expect(genders).toEqual(
      ['Female', 'Female', 'Female', 'Male', 'Male', 'Male'],
    )
  })

  test('isLocalVoiceId only matches the curated set', () => {
    expect(isLocalVoiceId('local:af_heart')).toBe(true)
    expect(isLocalVoiceId('aria')).toBe(false)
    expect(isLocalVoiceId('local:nope')).toBe(false)
  })

  test('picker includes the On-device voices by name lookup', () => {
    expect(articlePickerVoices(false).some(
      v => v.id === 'local:af_heart',
    )).toBe(true)
    expect(TTS_VOICES_BY_ID['local:af_heart']?.name).toBe('Heart')
  })

  test('preferred local voices survive resolution and cache sanitize', () => {
    expect(
      resolveEnglishArticleVoice('local:af_heart', 0, true),
    ).toBe('local:af_heart')
    expect(sanitizeVoiceCache({
      '/a': 'local:af_heart',
      '/b': 'nanami',
    })).toEqual({ '/a': 'local:af_heart' })
  })

  test('local voices never enter the automatic cycle', () => {
    for (const id of VOICE_CYCLE_IDS) {
      expect(isLocalVoiceId(id)).toBe(false)
    }
  })
})

describe('cycleIdsForSubscriptions', () => {
  test('uses the full English cycle when nothing is stored', () => {
    expect(cycleIdsForSubscriptions(null)).toEqual(VOICE_CYCLE_IDS)
    expect(cycleIdsForSubscriptions({})).toEqual(VOICE_CYCLE_IDS)
  })

  test('treats missing voices as enabled and drops explicit offs', () => {
    const ids = cycleIdsForSubscriptions({ neerja: false, nanami: true })
    expect(ids).not.toContain('neerja')
    expect(ids).toContain('aria')
    expect(ids).not.toContain('nanami')
  })
})

describe('VOICE_CYCLE_IDS', () => {
  test('only cycles English-capable adult voices', () => {
    for (const id of VOICE_CYCLE_IDS) {
      expect(isEnglishCapableVoiceId(id)).toBe(true)
      expect(CHILD_VOICE_IDS.has(id)).toBe(false)
    }
  })

  test('does not include child voices in automatic article cycling', () => {
    expect(VOICE_CYCLE_IDS).not.toContain('ana')
    expect(VOICE_CYCLE_IDS).not.toContain('maisie')
  })

  test('keeps English-locale and multilingual voices', () => {
    expect(VOICE_CYCLE_IDS).toContain('aria')
    expect(VOICE_CYCLE_IDS).toContain('neerja')
    expect(VOICE_CYCLE_IDS).toContain('luna')
    expect(VOICE_CYCLE_IDS).toContain('vivienne')
    expect(VOICE_CYCLE_IDS).toContain('seraphina')
    expect(VOICE_CYCLE_IDS).toContain('hyunsu')
  })

  test('excludes removed Edge voices davis/nancy/tony from every list', () => {
    for (const deadId of ['davis', 'nancy', 'tony']) {
      expect(TTS_VOICES.some(v => v.id === deadId)).toBe(false)
      expect(TTS_VOICE_ENGINES[deadId]).toBeUndefined()
      expect(VOICE_CYCLE_IDS).not.toContain(deadId)
      expect(ENGLISH_ARTICLE_VOICES.some(v => v.id === deadId)).toBe(false)
    }
  })

  test('excludes native-language Neural voices that mangle English', () => {
    for (const id of [
      'nanami', 'keita', 'sunhi', 'xiaoxiao', 'yunyang',
      'zariyah', 'hamed', 'dalia', 'jorge', 'elvira',
      'isabella', 'francisca', 'swara', 'madhur',
    ]) {
      expect(VOICE_CYCLE_IDS).not.toContain(id)
      expect(ENGLISH_ARTICLE_VOICES.some(v => v.id === id)).toBe(false)
    }
  })

  test('all cycle IDs exist in the main voices list', () => {
    for (const id of VOICE_CYCLE_IDS) {
      expect(TTS_VOICES_BY_ID[id]).toBeDefined()
    }
  })
})

describe('CHILD_VOICE_IDS', () => {
  test('contains exactly the voices marked as child', () => {
    const expected = TTS_VOICES.filter(v => v.child).map(v => v.id)
    expect(CHILD_VOICE_IDS.size).toBe(expected.length)
    for (const id of expected) {
      expect(CHILD_VOICE_IDS.has(id)).toBe(true)
    }
  })

  test('includes known child voices', () => {
    expect(CHILD_VOICE_IDS.has('ana')).toBe(true)
    expect(CHILD_VOICE_IDS.has('maisie')).toBe(true)
  })

  test('does not include adult voices', () => {
    expect(CHILD_VOICE_IDS.has('aria')).toBe(false)
    expect(CHILD_VOICE_IDS.has('guy')).toBe(false)
    expect(CHILD_VOICE_IDS.has('brian')).toBe(false)
  })
})

describe('containsAdultContent', () => {
  test('returns true for text containing sexual keywords', () => {
    expect(containsAdultContent('The article discusses sexual assault cases')).toBe(true)
    expect(containsAdultContent('pornography laws are being reviewed')).toBe(true)
  })

  test('returns true for text containing violence keywords', () => {
    expect(containsAdultContent('Multiple murders reported in the area')).toBe(true)
    expect(containsAdultContent('The terrorist attack shocked the nation')).toBe(true)
  })

  test('returns true for text containing drug keywords', () => {
    expect(containsAdultContent('Fentanyl overdose deaths are rising')).toBe(true)
    expect(containsAdultContent('cocaine trafficking ring busted')).toBe(true)
  })

  test('returns true for text containing alcohol keywords', () => {
    expect(containsAdultContent('New whiskey distillery opens downtown')).toBe(true)
    expect(containsAdultContent('Binge drinking on college campuses')).toBe(true)
  })

  test('returns true for text containing gun keywords', () => {
    expect(containsAdultContent('New firearms legislation proposed')).toBe(true)
    expect(containsAdultContent('Mass shooting at local mall')).toBe(true)
  })

  test('returns true for text containing smoking keywords', () => {
    expect(containsAdultContent('Teen vaping rates have doubled')).toBe(true)
    expect(containsAdultContent('Cigarette taxes are increasing')).toBe(true)
  })

  test('returns true for death and fatal event keywords', () => {
    expect(containsAdultContent('Three people died in a house fire')).toBe(true)
    expect(containsAdultContent('The crash was fatal for two victims')).toBe(true)
    expect(containsAdultContent('Police investigate the death of a local man')).toBe(true)
    expect(containsAdultContent('Firefighters battled a building fire overnight')).toBe(true)
    expect(containsAdultContent('Suicide rates among veterans increased')).toBe(true)
    expect(containsAdultContent('All passengers killed in the accident')).toBe(true)
    expect(containsAdultContent('Fatalities reported after the structure fire')).toBe(true)
    expect(containsAdultContent('Child drowned in backyard pool')).toBe(true)
    expect(containsAdultContent('Man choked to death on food')).toBe(true)
    expect(containsAdultContent('Victim suffocated before body was found')).toBe(true)
    expect(containsAdultContent('Runner collapsed during marathon')).toBe(true)
    expect(containsAdultContent('Driver died of cardiac arrest at the wheel')).toBe(true)
  })

  test('returns false for clean text', () => {
    expect(containsAdultContent('Bitcoin price reached new highs today')).toBe(false)
    expect(containsAdultContent('The weather will be sunny tomorrow')).toBe(false)
    expect(containsAdultContent('New technology startup raises funding')).toBe(false)
  })

  test('returns false for empty string', () => {
    expect(containsAdultContent('')).toBe(false)
  })

  test('matching is case-insensitive', () => {
    expect(containsAdultContent('MURDER case reopened')).toBe(true)
    expect(containsAdultContent('Murder Case Reopened')).toBe(true)
    expect(containsAdultContent('murder case reopened')).toBe(true)
  })

  test('uses word boundaries (no partial matches)', () => {
    // "drug" should match as a whole word but not inside "drugstore" — actually
    // "drug" at the start of "drugstore" IS a word boundary match, so let's
    // test a clear non-boundary case
    expect(containsAdultContent('The play was a smashing hit')).toBe(false)
    expect(containsAdultContent('She sextupled her investment')).toBe(false)
  })

  test('ADULT_CONTENT_KEYWORDS has a reasonable number of entries', () => {
    expect(ADULT_CONTENT_KEYWORDS.length).toBeGreaterThan(100)
  })
})
