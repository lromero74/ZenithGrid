export interface TTSVoice {
  id: string
  name: string
  gender: 'Female' | 'Male'
  locale: string
  style?: string
  desc?: string
  child?: boolean  // True for child/minor voices (content filtering)
}

export const TTS_VOICES: TTSVoice[] = [
  // US voices
  { id: 'aria', name: 'Aria', gender: 'Female', locale: 'US', style: 'News', desc: 'Clear' },
  { id: 'guy', name: 'Guy', gender: 'Male', locale: 'US', style: 'News', desc: 'Authoritative' },
  { id: 'jenny', name: 'Jenny', gender: 'Female', locale: 'US', style: 'General', desc: 'Friendly' },
  { id: 'brian', name: 'Brian', gender: 'Male', locale: 'US', style: 'Casual', desc: 'Approachable' },
  { id: 'emma', name: 'Emma', gender: 'Female', locale: 'US', style: 'Casual', desc: 'Cheerful' },
  { id: 'andrew', name: 'Andrew', gender: 'Male', locale: 'US', style: 'Casual', desc: 'Warm' },
  { id: 'ava', name: 'Ava', gender: 'Female', locale: 'US' },
  { id: 'ana', name: 'Ana', gender: 'Female', locale: 'US', child: true },
  { id: 'christopher', name: 'Christopher', gender: 'Male', locale: 'US' },
  {
    id: 'ava-multi', name: 'Ava Multilingual', gender: 'Female', locale: 'US',
    style: 'Premium', desc: 'Higher-fidelity',
  },
  {
    id: 'emma-multi', name: 'Emma Multilingual', gender: 'Female', locale: 'US',
    style: 'Premium', desc: 'Higher-fidelity',
  },
  {
    id: 'brian-multi', name: 'Brian Multilingual', gender: 'Male', locale: 'US',
    style: 'Premium', desc: 'Higher-fidelity',
  },
  {
    id: 'andrew-multi', name: 'Andrew Multilingual', gender: 'Male', locale: 'US',
    style: 'Premium', desc: 'Higher-fidelity',
  },
  { id: 'eric', name: 'Eric', gender: 'Male', locale: 'US' },
  { id: 'michelle', name: 'Michelle', gender: 'Female', locale: 'US' },
  { id: 'roger', name: 'Roger', gender: 'Male', locale: 'US' },
  { id: 'steffan', name: 'Steffan', gender: 'Male', locale: 'US' },
  // British voices
  { id: 'libby', name: 'Libby', gender: 'Female', locale: 'UK' },
  { id: 'sonia', name: 'Sonia', gender: 'Female', locale: 'UK' },
  { id: 'ryan', name: 'Ryan', gender: 'Male', locale: 'UK' },
  { id: 'thomas', name: 'Thomas', gender: 'Male', locale: 'UK' },
  { id: 'maisie', name: 'Maisie', gender: 'Female', locale: 'UK', child: true },
  // Australian voices
  { id: 'natasha', name: 'Natasha', gender: 'Female', locale: 'AU' },
  { id: 'william', name: 'William', gender: 'Male', locale: 'AU' },
  // Canadian voices
  { id: 'clara', name: 'Clara', gender: 'Female', locale: 'CA' },
  { id: 'liam', name: 'Liam', gender: 'Male', locale: 'CA' },
  // Irish voices
  { id: 'connor', name: 'Connor', gender: 'Male', locale: 'IE' },
  { id: 'emily', name: 'Emily', gender: 'Female', locale: 'IE' },
  // Indian English voices
  { id: 'neerja', name: 'Neerja', gender: 'Female', locale: 'IN' },
  {
    id: 'neerja-expressive', name: 'Neerja Expressive', gender: 'Female', locale: 'IN',
    style: 'Expressive', desc: 'Bright',
  },
  { id: 'prabhat', name: 'Prabhat', gender: 'Male', locale: 'IN' },
  // New Zealand voices
  { id: 'mitchell', name: 'Mitchell', gender: 'Male', locale: 'NZ' },
  { id: 'molly', name: 'Molly', gender: 'Female', locale: 'NZ' },
  // South African voices
  { id: 'leah', name: 'Leah', gender: 'Female', locale: 'ZA' },
  { id: 'luke', name: 'Luke', gender: 'Male', locale: 'ZA' },
  // Singapore voices
  { id: 'luna', name: 'Luna', gender: 'Female', locale: 'SG' },
  { id: 'wayne', name: 'Wayne', gender: 'Male', locale: 'SG' },
  // Hong Kong voices
  { id: 'sam', name: 'Sam', gender: 'Male', locale: 'HK' },
  { id: 'yan', name: 'Yan', gender: 'Female', locale: 'HK' },
  // Kenya voices
  { id: 'asilia', name: 'Asilia', gender: 'Female', locale: 'KE' },
  { id: 'chilemba', name: 'Chilemba', gender: 'Male', locale: 'KE' },
  // Nigeria voices
  { id: 'abeo', name: 'Abeo', gender: 'Male', locale: 'NG' },
  { id: 'ezinne', name: 'Ezinne', gender: 'Female', locale: 'NG' },
  // Philippines voices
  { id: 'james', name: 'James', gender: 'Male', locale: 'PH' },
  { id: 'rosa', name: 'Rosa', gender: 'Female', locale: 'PH' },
  // Tanzania voices
  { id: 'elimu', name: 'Elimu', gender: 'Male', locale: 'TZ' },
  { id: 'imani', name: 'Imani', gender: 'Female', locale: 'TZ' },
  // Global accented English news anchors
  { id: 'dalia', name: 'Dalia', gender: 'Female', locale: 'MX', style: 'General', desc: 'Mexican Spanish accent' },
  { id: 'jorge', name: 'Jorge', gender: 'Male', locale: 'MX', style: 'General', desc: 'Mexican Spanish accent' },
  { id: 'elvira', name: 'Elvira', gender: 'Female', locale: 'ES', style: 'General', desc: 'Spanish accent' },
  { id: 'ximena', name: 'Ximena', gender: 'Female', locale: 'ES', style: 'General', desc: 'Spanish accent' },
  { id: 'alvaro', name: 'Alvaro', gender: 'Male', locale: 'ES', style: 'General', desc: 'Spanish accent' },
  { id: 'vivienne', name: 'Vivienne', gender: 'Female', locale: 'FR', style: 'Premium', desc: 'French accent' },
  { id: 'remy', name: 'Remy', gender: 'Male', locale: 'FR', style: 'Premium', desc: 'French accent' },
  { id: 'seraphina', name: 'Seraphina', gender: 'Female', locale: 'DE', style: 'Premium', desc: 'German accent' },
  { id: 'florian', name: 'Florian', gender: 'Male', locale: 'DE', style: 'Premium', desc: 'German accent' },
  { id: 'isabella', name: 'Isabella', gender: 'Female', locale: 'IT', style: 'General', desc: 'Italian accent' },
  { id: 'giuseppe', name: 'Giuseppe', gender: 'Male', locale: 'IT', style: 'Premium', desc: 'Italian accent' },
  { id: 'francisca', name: 'Francisca', gender: 'Female', locale: 'BR', style: 'General', desc: 'Brazilian accent' },
  { id: 'thalita', name: 'Thalita', gender: 'Female', locale: 'BR', style: 'Premium', desc: 'Brazilian accent' },
  { id: 'swara', name: 'Swara', gender: 'Female', locale: 'IN', style: 'General', desc: 'Indian accent' },
  { id: 'madhur', name: 'Madhur', gender: 'Male', locale: 'IN', style: 'General', desc: 'Indian accent' },
  { id: 'nanami', name: 'Nanami', gender: 'Female', locale: 'JP', style: 'General', desc: 'Japanese accent' },
  { id: 'keita', name: 'Keita', gender: 'Male', locale: 'JP', style: 'General', desc: 'Japanese accent' },
  { id: 'sunhi', name: 'SunHi', gender: 'Female', locale: 'KR', style: 'General', desc: 'Korean accent' },
  { id: 'hyunsu', name: 'Hyunsu', gender: 'Male', locale: 'KR', style: 'Premium', desc: 'Korean accent' },
  { id: 'zariyah', name: 'Zariyah', gender: 'Female', locale: 'SA', style: 'General', desc: 'Arabic accent' },
  { id: 'hamed', name: 'Hamed', gender: 'Male', locale: 'SA', style: 'General', desc: 'Arabic accent' },
  { id: 'xiaoxiao', name: 'Xiaoxiao', gender: 'Female', locale: 'CN', style: 'News', desc: 'Mandarin accent' },
  { id: 'yunyang', name: 'Yunyang', gender: 'Male', locale: 'CN', style: 'News', desc: 'Mandarin accent' },
]

export const TTS_VOICES_BY_ID: Record<string, TTSVoice> = Object.fromEntries(
  TTS_VOICES.map(v => [v.id, v])
)

/**
 * First-class on-device (local Kokoro ONNX) voices, shown in the picker as
 * an "On-device" group. IDs use the `local:` namespace so the backend can
 * branch: local IDs synthesize via Kokoro directly, Edge IDs keep the
 * edge-first chain with Kokoro fallback. Keep in sync with backend
 * ``app.news_routers.news_tts_router.LOCAL_TTS_VOICES`` — six American
 * English voices, grade C+ or better upstream.
 */
export const LOCAL_TTS_VOICES: TTSVoice[] = [
  { id: 'local:af_heart', name: 'Heart', gender: 'Female', locale: 'US' },
  { id: 'local:af_bella', name: 'Bella', gender: 'Female', locale: 'US' },
  { id: 'local:af_sarah', name: 'Sarah', gender: 'Female', locale: 'US' },
  { id: 'local:am_fenrir', name: 'Fenrir', gender: 'Male', locale: 'US' },
  { id: 'local:am_michael', name: 'Michael', gender: 'Male', locale: 'US' },
  { id: 'local:am_puck', name: 'Puck', gender: 'Male', locale: 'US' },
]

for (const voice of LOCAL_TTS_VOICES) {
  TTS_VOICES_BY_ID[voice.id] = voice
}

export const LOCAL_VOICE_IDS: Set<string> = new Set(
  LOCAL_TTS_VOICES.map(v => v.id)
)

/** True for selectable on-device Kokoro voices (`local:` namespace). */
export function isLocalVoiceId(voiceId: string): boolean {
  return LOCAL_VOICE_IDS.has(voiceId)
}

/**
 * Edge TTS engine names. Keep in sync with backend
 * ``app.news_routers.news_tts_router.TTS_VOICES``.
 *
 * The locale prefix is the intelligibility metric for English articles:
 * ``en-*`` models are trained on English; ``*MultilingualNeural`` models are
 * trained to speak English plus other languages. Language-specific Neural
 * voices (ja-JP, zh-CN, ko-KR-SunHi, es-*, ar-SA, hi-IN, …) map English
 * through a non-English phoneme set and are hard to understand.
 */
export const TTS_VOICE_ENGINES: Record<string, string> = {
  aria: 'en-US-AriaNeural',
  guy: 'en-US-GuyNeural',
  jenny: 'en-US-JennyNeural',
  brian: 'en-US-BrianNeural',
  emma: 'en-US-EmmaNeural',
  andrew: 'en-US-AndrewNeural',
  ava: 'en-US-AvaNeural',
  ana: 'en-US-AnaNeural',
  christopher: 'en-US-ChristopherNeural',
  'ava-multi': 'en-US-AvaMultilingualNeural',
  'emma-multi': 'en-US-EmmaMultilingualNeural',
  'brian-multi': 'en-US-BrianMultilingualNeural',
  'andrew-multi': 'en-US-AndrewMultilingualNeural',
  eric: 'en-US-EricNeural',
  michelle: 'en-US-MichelleNeural',
  roger: 'en-US-RogerNeural',
  steffan: 'en-US-SteffanNeural',
  libby: 'en-GB-LibbyNeural',
  sonia: 'en-GB-SoniaNeural',
  ryan: 'en-GB-RyanNeural',
  thomas: 'en-GB-ThomasNeural',
  maisie: 'en-GB-MaisieNeural',
  natasha: 'en-AU-NatashaNeural',
  william: 'en-AU-WilliamMultilingualNeural',
  clara: 'en-CA-ClaraNeural',
  liam: 'en-CA-LiamNeural',
  connor: 'en-IE-ConnorNeural',
  emily: 'en-IE-EmilyNeural',
  neerja: 'en-IN-NeerjaNeural',
  'neerja-expressive': 'en-IN-NeerjaExpressiveNeural',
  prabhat: 'en-IN-PrabhatNeural',
  mitchell: 'en-NZ-MitchellNeural',
  molly: 'en-NZ-MollyNeural',
  leah: 'en-ZA-LeahNeural',
  luke: 'en-ZA-LukeNeural',
  luna: 'en-SG-LunaNeural',
  wayne: 'en-SG-WayneNeural',
  sam: 'en-HK-SamNeural',
  yan: 'en-HK-YanNeural',
  asilia: 'en-KE-AsiliaNeural',
  chilemba: 'en-KE-ChilembaNeural',
  abeo: 'en-NG-AbeoNeural',
  ezinne: 'en-NG-EzinneNeural',
  james: 'en-PH-JamesNeural',
  rosa: 'en-PH-RosaNeural',
  elimu: 'en-TZ-ElimuNeural',
  imani: 'en-TZ-ImaniNeural',
  dalia: 'es-MX-DaliaNeural',
  jorge: 'es-MX-JorgeNeural',
  elvira: 'es-ES-ElviraNeural',
  ximena: 'es-ES-XimenaNeural',
  alvaro: 'es-ES-AlvaroNeural',
  vivienne: 'fr-FR-VivienneMultilingualNeural',
  remy: 'fr-FR-RemyMultilingualNeural',
  seraphina: 'de-DE-SeraphinaMultilingualNeural',
  florian: 'de-DE-FlorianMultilingualNeural',
  isabella: 'it-IT-IsabellaNeural',
  giuseppe: 'it-IT-GiuseppeMultilingualNeural',
  francisca: 'pt-BR-FranciscaNeural',
  thalita: 'pt-BR-ThalitaMultilingualNeural',
  swara: 'hi-IN-SwaraNeural',
  madhur: 'hi-IN-MadhurNeural',
  nanami: 'ja-JP-NanamiNeural',
  keita: 'ja-JP-KeitaNeural',
  sunhi: 'ko-KR-SunHiNeural',
  hyunsu: 'ko-KR-HyunsuMultilingualNeural',
  zariyah: 'ar-SA-ZariyahNeural',
  hamed: 'ar-SA-HamedNeural',
  xiaoxiao: 'zh-CN-XiaoxiaoNeural',
  yunyang: 'zh-CN-YunyangNeural',
}

export function isEnglishCapableEngine(engine: string): boolean {
  return engine.startsWith('en-') || engine.includes('MultilingualNeural')
}

export function isEnglishCapableVoiceId(voiceId: string): boolean {
  const engine = TTS_VOICE_ENGINES[voiceId]
  return Boolean(engine && isEnglishCapableEngine(engine))
}

/**
 * Pick a voice for an English article.
 *
 * Resume/history can still hold a native-language Neural id from before the
 * English-capable filter. Those must not win over the cycle.
 */
export function resolveEnglishArticleVoice(
  preferred: string | undefined,
  articleIndex: number,
  cycleEnabled: boolean,
  cycleIds: string[] = VOICE_CYCLE_IDS,
): string | undefined {
  // Explicit on-device selections always win — they read English by design
  // and never enter the automatic Edge-voice cycle.
  if (preferred && isLocalVoiceId(preferred)) {
    return preferred
  }
  if (preferred && isEnglishCapableVoiceId(preferred)) {
    return preferred
  }
  if (cycleEnabled && cycleIds.length > 0) {
    const index = ((articleIndex % cycleIds.length) + cycleIds.length) % cycleIds.length
    return cycleIds[index]
  }
  if (preferred) {
    return 'aria'
  }
  return undefined
}

export function sanitizeVoiceCache(
  cache: Record<string, string>,
): Record<string, string> {
  const next: Record<string, string> = {}
  for (const [url, voiceId] of Object.entries(cache)) {
    if (isEnglishCapableVoiceId(voiceId) || isLocalVoiceId(voiceId)) {
      next[url] = voiceId
    }
  }
  return next
}

export function articlePickerVoices(includeChildren: boolean): TTSVoice[] {
  return [
    ...ENGLISH_ARTICLE_VOICES.filter((voice) => includeChildren || !voice.child),
    ...LOCAL_TTS_VOICES,
  ]
}

export function cycleIdsForSubscriptions(
  enabled: Record<string, boolean> | null | undefined,
): string[] {
  if (!enabled || Object.keys(enabled).length === 0) {
    return VOICE_CYCLE_IDS
  }
  const selected = VOICE_CYCLE_IDS.filter((id) => enabled[id] !== false)
  return selected.length > 0 ? selected : VOICE_CYCLE_IDS
}

/** Voices allowed to auto-read or be picked for English news articles. */
export const ENGLISH_ARTICLE_VOICES: TTSVoice[] = TTS_VOICES.filter(
  (v) => isEnglishCapableVoiceId(v.id),
)

export const VOICE_CYCLE_IDS: string[] = ENGLISH_ARTICLE_VOICES
  .filter(v => !v.child)
  .map(v => v.id)

// Child voice IDs — used for adult content filtering
export const CHILD_VOICE_IDS: Set<string> = new Set(
  TTS_VOICES.filter(v => v.child).map(v => v.id)
)

// Keywords that flag content as unsuitable for child voices (case-insensitive).
// Errs on the side of caution — a false positive just means an adult voice reads it instead.
export const ADULT_CONTENT_KEYWORDS: string[] = [
  // Sexual content
  'sex', 'sexual', 'sexuality', 'sexually', 'sex worker',
  'intercourse', 'orgasm', 'erotic', 'erotica',
  'seduction', 'seduce', 'foreplay', 'kink', 'kinky', 'fetish',
  'arousal', 'aroused', 'libido', 'pleasure',
  'pornography', 'pornographic', 'porn',
  'prostitution', 'prostitute', 'escort service',
  'strip club', 'stripper', 'lap dance',
  'rape', 'raped', 'rapist', 'raping',
  'sexual assault', 'sexually assaulted',
  'molestation', 'molested', 'molester',
  'pedophile', 'paedophile', 'pedophilia',
  'trafficking', 'sex trafficking',
  'transsexual', 'transexual',
  'sexual affair', 'extramarital', 'adultery', 'infidelity',
  'illicit', 'obscene', 'obscenity', 'indecent',

  // Guns and weapons
  'firearm', 'firearms', 'handgun', 'pistol', 'revolver',
  'rifle', 'shotgun', 'assault rifle', 'semi-automatic',
  'ammunition', 'ammo', 'bullet', 'bullets',
  'gunshot', 'gunfire', 'shooter', 'gunman',
  'mass shooting', 'school shooting',

  // Alcohol
  'alcohol', 'alcoholic', 'alcoholism',
  'drunk', 'drunken', 'intoxicated', 'intoxication',
  'beer', 'whiskey', 'vodka', 'tequila', 'rum',
  'cocktail', 'liquor', 'wine',
  'binge drinking', 'hangover',
  'brewery', 'distillery', 'bartender',

  // Smoking and tobacco
  'smoking', 'cigarette', 'cigarettes', 'tobacco',
  'vaping', 'vape', 'e-cigarette', 'nicotine',
  'cigar', 'cigars',

  // Drugs
  'drug', 'drugs',
  'cocaine', 'heroin', 'methamphetamine', 'meth',
  'fentanyl', 'opioid', 'opioids', 'opiate',
  'marijuana', 'cannabis', 'weed',
  'ecstasy', 'mdma', 'lsd', 'psychedelic',
  'drug abuse', 'drug addict', 'drug addiction',
  'overdose', 'overdosed',
  'drug dealer', 'drug trafficking', 'cartel',
  'narcotics', 'narcotic',

  // Violence
  'murder', 'murdered', 'murderer', 'murders',
  'homicide', 'manslaughter', 'infanticide',
  'serial killer', 'assassination', 'assassinated',
  'genocide', 'ethnic cleansing',
  'torture', 'tortured',
  'dismember', 'dismembered', 'dismemberment',
  'decapitate', 'decapitated', 'beheading',
  'suicide bombing', 'suicide bomber',
  'stabbing', 'stabbed to death',
  'child abuse', 'domestic violence',
  'violent crime', 'violent attack',
  'bloodshed', 'bloodbath', 'massacre',
  'bombing', 'terrorist', 'terrorism',
  'hostage', 'kidnapping', 'kidnapped',
  'beating', 'beaten to death',
  'arson', 'arsonist',

  // Death and fatal events (house fire, accidents, tragedies)
  'death', 'deaths',
  'died', 'dying',
  'killed', 'killing',
  'fatal', 'fatality', 'fatalities',
  'casualty', 'casualties',
  'victim', 'victims',
  'suicide', 'suicidal',
  'executed', 'execution',
  'perished', 'perish',
  'house fire', 'building fire', 'apartment fire', 'structure fire',
  'dead', 'bodies found', 'body found',
  'crash victim', 'accident victim',
  'drowning', 'drowned', 'drown',
  'choking', 'choked', 'choke', 'asphyxiation', 'asphyxiated',
  'suffocation', 'suffocated',
  'strangulation', 'strangled',
  'cardiac arrest', 'heart attack',
  'hit-and-run', 'struck and killed',
  'collapsed', 'collapse', 'crushed',
  'fell to death', 'fall victim',
  'burned to death', 'died in the fire',

  // War and armed conflict
  'war crimes', 'war crime',
  'warzone', 'war zone',
  'airstrike', 'air strike',
  'civilian deaths', 'civilian casualties',
  'collateral damage',
  'combat zone', 'battlefield',
  'atrocity', 'atrocities',

  // Hate crimes and extremism
  'hate crime', 'hate crimes',
  'racially motivated',
  'white supremacy', 'white supremacist',
  'neo-nazi', 'neo-nazism',
  'extremist', 'extremism', 'radicalized',

  // Abortion and pregnancy loss
  'abortion', 'aborted',
  'miscarriage', 'stillborn', 'stillbirth',

  // Self-harm
  'self-harm', 'self-inflicted',
  'cutting himself', 'cutting herself',

  // Graphic/disturbing crime scene
  'mutilated', 'mutilation',
  'autopsy', 'morgue',
  'decomposed body',

  // Animal cruelty
  'animal cruelty', 'animal abuse',
  'tortured animal', 'animals killed',

  // Abuse (broader)
  'physical abuse', 'sexual abuse', 'abuse victim',
  'neglect', 'neglected', 'starvation',
  'starved to death',
]

// Precompiled regex for efficient matching
const _adultPattern = new RegExp(
  '\\b(' + ADULT_CONTENT_KEYWORDS.map(k => k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')\\b',
  'i'
)

/** Returns true if text contains adult content keywords */
export function containsAdultContent(text: string): boolean {
  return _adultPattern.test(text)
}
