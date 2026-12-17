import type { WordTiming } from '../../hooks/useTTSSync'

export interface ArticleItem {
  id?: number  // DB article ID (for TTS caching)
  title: string
  url: string
  source: string
  source_name: string
  published: string | null
  thumbnail: string | null
  summary: string | null
  category?: string
  content?: string  // Full article content (markdown)
  is_seen?: boolean
  has_issue?: boolean
}

export interface ArticleVoiceCache {
  [articleUrl: string]: string  // Maps article URL to voice ID
}

export interface ArticleReaderContextType {
  // Playlist state
  playlist: ArticleItem[]
  currentIndex: number
  isPlaying: boolean
  showMiniPlayer: boolean
  isExpanded: boolean
  currentArticle: ArticleItem | null

  // TTS state (proxied from useTTSSync)
  isLoading: boolean
  isPaused: boolean
  isReady: boolean
  error: string | null
  words: WordTiming[]
  currentWordIndex: number
  currentTime: number
  duration: number
  currentVoice: string
  playbackRate: number
  volume: number
  engine: string | null

  // Content state
  articleContent: string | null
  articleContentLoading: boolean
  isSummaryOnly: boolean

  // Voice cycling
  voiceCycleEnabled: boolean
  toggleVoiceCycle: () => void
  voiceEnabled: Record<string, boolean>
  setVoiceSubscription: (voiceId: string, enabled: boolean) => void

  // Read Next (auto-advance to the next article when one finishes)
  readNext: boolean
  setReadNext: (enabled: boolean) => void
  // Sync the news list's current filtered set; auto-advance follows it
  setFilteredSet: (articles: ArticleItem[]) => void

  // Offline wait (dead-zone guard): network errors freeze the playlist
  // instead of skipping. True while waiting for reconnection.
  isWaitingForConnection: boolean
  // Set when the wait expires (playlist paused) — cleared on next play/stop.
  offlineWaitMessage: string | null

  // Resume prompt
  pendingResume: TTSSession | null
  resumeSession: () => void
  dismissResume: () => void

  // Actions
  openArticle: (article: ArticleItem, allArticles?: ArticleItem[]) => void
  startPlaylist: (articles: ArticleItem[], startIndex?: number, startExpanded?: boolean, userInitiated?: boolean, retryBroken?: boolean) => void
  stopPlaylist: () => void
  playArticle: (index: number) => void
  nextArticle: () => void
  previousArticle: () => void
  retryArticle: () => void
  toggleExpanded: () => void
  closeMiniPlayer: () => void
  setExpanded: (expanded: boolean) => void

  // TTS actions (proxied)
  play: () => void
  pause: () => void
  resume: () => void
  stop: () => void
  replay: () => void
  seekToWord: (index: number) => void
  seekToTime: (time: number) => void
  skipWords: (count: number) => void
  setVoice: (voice: string) => void
  setRate: (rate: number) => void
  setVolume: (volume: number) => void
  setVolumeImmediate: (volume: number) => void

  // Direct audio access (for smooth progress bar animation)
  getPlaybackState: () => { currentTime: number; duration: number }

  // Voice cache
  getVoiceForArticle: (articleUrl: string) => string | null
}

export interface TTSSession {
  playlist: ArticleItem[]
  currentIndex: number
  timestamp: number
  readNext: boolean
  continuousPlay?: boolean  // Legacy field, from sessions saved before the Read Next rename
  currentTime?: number    // Playback position in seconds
  voice?: string          // Voice ID used for the current article
  playbackRate?: number   // Playback speed
}
