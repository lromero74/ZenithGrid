/**
 * Genre timbre tables and section character for the seeded song factory:
 * per-genre ADSR envelopes, filter cutoffs, intensity maps, section density
 * and rest probability. Pure data + lookups, consumed by songFactory.ts.
 */

// ---------------------------------------------------------------------------
// ADSR Envelope Configs (per-genre, per-channel)
// ---------------------------------------------------------------------------

interface AdsrConfig {
  attack: number; decay: number; sustain: number; release: number
}

interface GenreAdsrSet {
  bass: AdsrConfig
  lead: AdsrConfig
  pad: AdsrConfig
  arp: AdsrConfig
}

export const GENRE_ADSR: Record<string, GenreAdsrSet> = {
  synthwave:  { bass: { attack: 0.02, decay: 0.1, sustain: 0.6, release: 0.05 }, lead: { attack: 0.005, decay: 0.05, sustain: 0.8, release: 0.1 }, pad: { attack: 0.2, decay: 0.3, sustain: 0.5, release: 0.3 }, arp: { attack: 0.005, decay: 0.03, sustain: 0.3, release: 0.05 } },
  chiptune:   { bass: { attack: 0.005, decay: 0.02, sustain: 0.8, release: 0.02 }, lead: { attack: 0.001, decay: 0.01, sustain: 0.9, release: 0.02 }, pad: { attack: 0.01, decay: 0.05, sustain: 0.7, release: 0.05 }, arp: { attack: 0.001, decay: 0.01, sustain: 0.6, release: 0.02 } },
  lofi:       { bass: { attack: 0.02, decay: 0.1, sustain: 0.5, release: 0.1 }, lead: { attack: 0.01, decay: 0.08, sustain: 0.5, release: 0.15 }, pad: { attack: 0.15, decay: 0.2, sustain: 0.5, release: 0.25 }, arp: { attack: 0.01, decay: 0.05, sustain: 0.4, release: 0.08 } },
  ambient:    { bass: { attack: 0.1, decay: 0.3, sustain: 0.4, release: 0.5 }, lead: { attack: 0.15, decay: 0.4, sustain: 0.3, release: 0.5 }, pad: { attack: 0.5, decay: 0.5, sustain: 0.4, release: 0.8 }, arp: { attack: 0.1, decay: 0.2, sustain: 0.3, release: 0.3 } },
  jazz:       { bass: { attack: 0.01, decay: 0.05, sustain: 0.7, release: 0.08 }, lead: { attack: 0.01, decay: 0.08, sustain: 0.6, release: 0.15 }, pad: { attack: 0.1, decay: 0.2, sustain: 0.6, release: 0.2 }, arp: { attack: 0.005, decay: 0.04, sustain: 0.5, release: 0.08 } },
  classical:  { bass: { attack: 0.02, decay: 0.08, sustain: 0.6, release: 0.12 }, lead: { attack: 0.01, decay: 0.06, sustain: 0.7, release: 0.15 }, pad: { attack: 0.15, decay: 0.25, sustain: 0.5, release: 0.3 }, arp: { attack: 0.01, decay: 0.04, sustain: 0.5, release: 0.08 } },
  blues:      { bass: { attack: 0.01, decay: 0.06, sustain: 0.65, release: 0.08 }, lead: { attack: 0.005, decay: 0.05, sustain: 0.7, release: 0.12 }, pad: { attack: 0.1, decay: 0.15, sustain: 0.55, release: 0.2 }, arp: { attack: 0.005, decay: 0.04, sustain: 0.5, release: 0.06 } },
  rock:       { bass: { attack: 0.01, decay: 0.05, sustain: 0.7, release: 0.05 }, lead: { attack: 0.005, decay: 0.03, sustain: 0.85, release: 0.08 }, pad: { attack: 0.08, decay: 0.15, sustain: 0.6, release: 0.15 }, arp: { attack: 0.005, decay: 0.03, sustain: 0.5, release: 0.05 } },
  edm:        { bass: { attack: 0.005, decay: 0.05, sustain: 0.7, release: 0.03 }, lead: { attack: 0.005, decay: 0.04, sustain: 0.8, release: 0.08 }, pad: { attack: 0.15, decay: 0.2, sustain: 0.5, release: 0.25 }, arp: { attack: 0.003, decay: 0.02, sustain: 0.4, release: 0.03 } },
  latin:      { bass: { attack: 0.01, decay: 0.05, sustain: 0.65, release: 0.06 }, lead: { attack: 0.008, decay: 0.05, sustain: 0.7, release: 0.1 }, pad: { attack: 0.1, decay: 0.15, sustain: 0.55, release: 0.2 }, arp: { attack: 0.005, decay: 0.03, sustain: 0.5, release: 0.05 } },
  funk:       { bass: { attack: 0.005, decay: 0.04, sustain: 0.7, release: 0.04 }, lead: { attack: 0.005, decay: 0.03, sustain: 0.8, release: 0.08 }, pad: { attack: 0.08, decay: 0.12, sustain: 0.55, release: 0.15 }, arp: { attack: 0.003, decay: 0.025, sustain: 0.45, release: 0.04 } },
  reggae:     { bass: { attack: 0.02, decay: 0.08, sustain: 0.6, release: 0.1 }, lead: { attack: 0.01, decay: 0.06, sustain: 0.6, release: 0.12 }, pad: { attack: 0.1, decay: 0.15, sustain: 0.5, release: 0.2 }, arp: { attack: 0.008, decay: 0.04, sustain: 0.5, release: 0.08 } },
  celtic:     { bass: { attack: 0.01, decay: 0.06, sustain: 0.65, release: 0.08 }, lead: { attack: 0.005, decay: 0.04, sustain: 0.75, release: 0.1 }, pad: { attack: 0.1, decay: 0.2, sustain: 0.5, release: 0.2 }, arp: { attack: 0.005, decay: 0.03, sustain: 0.5, release: 0.06 } },
  arabic:     { bass: { attack: 0.01, decay: 0.06, sustain: 0.6, release: 0.08 }, lead: { attack: 0.008, decay: 0.05, sustain: 0.7, release: 0.12 }, pad: { attack: 0.12, decay: 0.2, sustain: 0.5, release: 0.25 }, arp: { attack: 0.005, decay: 0.035, sustain: 0.5, release: 0.06 } },
  japanese:   { bass: { attack: 0.05, decay: 0.15, sustain: 0.5, release: 0.2 }, lead: { attack: 0.08, decay: 0.2, sustain: 0.4, release: 0.3 }, pad: { attack: 0.3, decay: 0.35, sustain: 0.45, release: 0.5 }, arp: { attack: 0.05, decay: 0.1, sustain: 0.35, release: 0.15 } },
  cinematic:  { bass: { attack: 0.05, decay: 0.15, sustain: 0.5, release: 0.2 }, lead: { attack: 0.08, decay: 0.2, sustain: 0.4, release: 0.3 }, pad: { attack: 0.4, decay: 0.4, sustain: 0.45, release: 0.6 }, arp: { attack: 0.05, decay: 0.1, sustain: 0.35, release: 0.15 } },
  disco:      { bass: { attack: 0.005, decay: 0.04, sustain: 0.7, release: 0.04 }, lead: { attack: 0.005, decay: 0.03, sustain: 0.8, release: 0.08 }, pad: { attack: 0.1, decay: 0.15, sustain: 0.55, release: 0.2 }, arp: { attack: 0.003, decay: 0.025, sustain: 0.4, release: 0.04 } },
  bossanova:  { bass: { attack: 0.01, decay: 0.06, sustain: 0.6, release: 0.08 }, lead: { attack: 0.01, decay: 0.06, sustain: 0.6, release: 0.12 }, pad: { attack: 0.12, decay: 0.2, sustain: 0.5, release: 0.25 }, arp: { attack: 0.008, decay: 0.04, sustain: 0.45, release: 0.08 } },
  metal:      { bass: { attack: 0.005, decay: 0.03, sustain: 0.8, release: 0.03 }, lead: { attack: 0.003, decay: 0.02, sustain: 0.9, release: 0.05 }, pad: { attack: 0.05, decay: 0.1, sustain: 0.7, release: 0.1 }, arp: { attack: 0.003, decay: 0.02, sustain: 0.5, release: 0.03 } },
  electronic: { bass: { attack: 0.005, decay: 0.05, sustain: 0.65, release: 0.04 }, lead: { attack: 0.005, decay: 0.04, sustain: 0.75, release: 0.08 }, pad: { attack: 0.2, decay: 0.25, sustain: 0.45, release: 0.3 }, arp: { attack: 0.003, decay: 0.025, sustain: 0.4, release: 0.04 } },
}

// Default ADSR for genres not explicitly listed
export const DEFAULT_ADSR: GenreAdsrSet = {
  bass: { attack: 0.02, decay: 0.08, sustain: 0.6, release: 0.05 },
  lead: { attack: 0.005, decay: 0.04, sustain: 0.8, release: 0.1 },
  pad:  { attack: 0.15, decay: 0.2, sustain: 0.5, release: 0.3 },
  arp:  { attack: 0.005, decay: 0.03, sustain: 0.4, release: 0.05 },
}

// ---------------------------------------------------------------------------
// Per-Genre Filter Configs
// ---------------------------------------------------------------------------

interface GenreFilterSet {
  bass: number
  pad: number
  arp: number
  lead: number
  delay?: number
  delayFeedback?: number
}

export const GENRE_FILTERS: Record<string, GenreFilterSet> = {
  synthwave:  { bass: 600, pad: 1500, arp: 3000, lead: 2000, delay: 0.2, delayFeedback: 0.25 },
  chiptune:   { bass: 4000, pad: 2000, arp: 5000, lead: 4000 },
  lofi:       { bass: 400, pad: 800, arp: 1200, lead: 1000, delay: 0.1, delayFeedback: 0.2 },
  ambient:    { bass: 300, pad: 600, arp: 1500, lead: 800, delay: 0.4, delayFeedback: 0.35 },
  jazz:       { bass: 500, pad: 1200, arp: 2000, lead: 1500, delay: 0.15, delayFeedback: 0.2 },
  classical:  { bass: 600, pad: 1500, arp: 2500, lead: 2000 },
  blues:      { bass: 450, pad: 1000, arp: 1800, lead: 1200, delay: 0.12, delayFeedback: 0.2 },
  rock:       { bass: 700, pad: 1200, arp: 2500, lead: 2000 },
  edm:        { bass: 1000, pad: 2000, arp: 4000, lead: 3000, delay: 0.15, delayFeedback: 0.3 },
  latin:      { bass: 500, pad: 1200, arp: 2200, lead: 1800, delay: 0.1, delayFeedback: 0.2 },
  funk:       { bass: 600, pad: 1200, arp: 2500, lead: 2000 },
  reggae:     { bass: 400, pad: 1000, arp: 1800, lead: 1200, delay: 0.2, delayFeedback: 0.3 },
  celtic:     { bass: 500, pad: 1500, arp: 2500, lead: 2000, delay: 0.15, delayFeedback: 0.2 },
  arabic:     { bass: 400, pad: 1200, arp: 2200, lead: 1500, delay: 0.15, delayFeedback: 0.25 },
  japanese:   { bass: 350, pad: 700, arp: 1500, lead: 1000, delay: 0.3, delayFeedback: 0.3 },
  cinematic:  { bass: 350, pad: 700, arp: 1800, lead: 1000, delay: 0.35, delayFeedback: 0.3 },
  disco:      { bass: 700, pad: 1500, arp: 3500, lead: 2500, delay: 0.15, delayFeedback: 0.2 },
  bossanova:  { bass: 450, pad: 1000, arp: 1800, lead: 1200, delay: 0.15, delayFeedback: 0.2 },
  metal:      { bass: 800, pad: 1000, arp: 3000, lead: 2500 },
  electronic: { bass: 600, pad: 1500, arp: 3500, lead: 2500, delay: 0.2, delayFeedback: 0.3 },
}

// ---------------------------------------------------------------------------
// Per-Genre Intensity Maps
// ---------------------------------------------------------------------------

type IntensityCategory = 'arcade' | 'chill' | 'strategic' | 'highEnergy'

export const INTENSITY_MAPS: Record<IntensityCategory, Record<number, string[]>> = {
  arcade: {
    0:    ['drums', 'bass'],
    200:  ['drums', 'bass', 'pad'],
    500:  ['drums', 'bass', 'pad', 'arp'],
    1000: ['drums', 'bass', 'pad', 'arp', 'lead'],
  },
  chill: {
    0:    ['pad'],
    300:  ['pad', 'bass'],
    1000: ['pad', 'bass', 'arp'],
    2000: ['pad', 'bass', 'arp', 'drums'],
    3000: ['pad', 'bass', 'arp', 'drums', 'lead'],
  },
  strategic: {
    0:    ['pad', 'bass'],
    400:  ['pad', 'bass', 'drums'],
    1000: ['pad', 'bass', 'drums', 'arp'],
    1500: ['pad', 'bass', 'drums', 'arp', 'lead'],
  },
  highEnergy: {
    0:    ['drums', 'bass'],
    150:  ['drums', 'bass', 'pad'],
    400:  ['drums', 'bass', 'pad', 'arp'],
    800:  ['drums', 'bass', 'pad', 'arp', 'lead'],
  },
}

export const GENRE_INTENSITY_CATEGORY: Record<string, IntensityCategory> = {
  synthwave: 'arcade', chiptune: 'arcade', edm: 'highEnergy', metal: 'highEnergy',
  rock: 'highEnergy', disco: 'arcade', funk: 'highEnergy', electronic: 'highEnergy',
  ambient: 'chill', japanese: 'chill', lofi: 'chill', bossanova: 'chill',
  jazz: 'strategic', classical: 'strategic', blues: 'strategic', celtic: 'strategic',
  latin: 'strategic', arabic: 'strategic', cinematic: 'strategic', reggae: 'chill',
}

// ---------------------------------------------------------------------------
// Section Density Config
// ---------------------------------------------------------------------------

interface SectionCharacter {
  /** Which channels are active (others muted in pattern). */
  activeChannels: string[]
  /** Velocity multiplier 0–1. */
  velocityMul: number
  /** Melodic density: 'sparse' | 'medium' | 'full'. */
  density: 'sparse' | 'medium' | 'full'
  /** Whether to add drum fill on last bar. */
  drumFill: boolean
}

export function getSectionCharacter(sectionName: string): SectionCharacter {
  if (sectionName === 'intro') {
    return { activeChannels: ['bass', 'drums'], velocityMul: 0.6, density: 'sparse', drumFill: false }
  }
  if (sectionName === 'outro') {
    return { activeChannels: ['bass', 'drums', 'pad'], velocityMul: 0.5, density: 'sparse', drumFill: false }
  }
  if (sectionName.includes('verse')) {
    return { activeChannels: ['bass', 'drums', 'pad', 'lead'], velocityMul: 0.75, density: 'medium', drumFill: true }
  }
  if (sectionName.includes('chorus') || sectionName.includes('drop')) {
    return { activeChannels: ['bass', 'drums', 'pad', 'lead', 'arp'], velocityMul: 1.0, density: 'full', drumFill: true }
  }
  if (sectionName.includes('bridge')) {
    return { activeChannels: ['bass', 'drums', 'pad', 'lead'], velocityMul: 0.7, density: 'medium', drumFill: false }
  }
  if (sectionName.includes('break') || sectionName.includes('breakdown')) {
    return { activeChannels: ['bass', 'pad'], velocityMul: 0.4, density: 'sparse', drumFill: false }
  }
  if (sectionName.includes('build')) {
    return { activeChannels: ['bass', 'drums', 'pad', 'arp'], velocityMul: 0.85, density: 'medium', drumFill: true }
  }
  if (sectionName.includes('climax')) {
    return { activeChannels: ['bass', 'drums', 'pad', 'lead', 'arp'], velocityMul: 1.0, density: 'full', drumFill: true }
  }
  // Default: verse-like
  return { activeChannels: ['bass', 'drums', 'pad', 'lead'], velocityMul: 0.75, density: 'medium', drumFill: true }
}

// ---------------------------------------------------------------------------
// Genre-Specific Rest Probability
// ---------------------------------------------------------------------------

export function getRestProbability(genre: string, sectionName: string): number {
  const base: Record<string, number> = {
    ambient: 0.4, japanese: 0.35, cinematic: 0.3, lofi: 0.25,
    jazz: 0.25, blues: 0.2, bossanova: 0.2, classical: 0.2,
    reggae: 0.2, celtic: 0.15, latin: 0.15, funk: 0.15,
    synthwave: 0.15, rock: 0.12, disco: 0.12, edm: 0.25,
    chiptune: 0.1, metal: 0.08, electronic: 0.2, arabic: 0.2,
  }
  const prob = base[genre] ?? 0.15
  // More rests in intro/outro, fewer in chorus/drop
  if (sectionName === 'intro' || sectionName === 'outro') return Math.min(prob + 0.15, 0.6)
  if (sectionName.includes('chorus') || sectionName.includes('drop') || sectionName.includes('climax'))
    return Math.max(prob - 0.05, 0.05)
  return prob
}
