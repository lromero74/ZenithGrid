/**
 * useNewsData Hook
 *
 * Manages data fetching for news articles and videos.
 * Uses React Query for caching and automatic refetching.
 *
 * Articles are paginated + filtered server-side (categories/sources/seen/
 * full_articles_only sent as query params) — NOT fetched in full and
 * filtered client-side. That used to mean one 20+ MB response per page
 * load/15-min refresh for accounts with a large retention window.
 */

import { useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { authFetch } from '../../../services/api'
import { NewsResponse, NewsSource, VideoResponse } from '../../../types/newsTypes'

/** null means "the current filter selection matches nothing" (e.g. zero
 * categories selected) — skip the network round trip entirely. */
export interface ArticleQueryParams {
  page: number
  pageSize: number
  categories?: string[]
  sources?: string[]
  seen?: 'seen' | 'unseen' | 'broken'
  fullArticlesOnly?: boolean
}

interface UseNewsDataOptions {
  /** When true, suppresses auto-refetch to avoid disrupting the user */
  isUserEngaged?: boolean
  articleParams: ArticleQueryParams | null
}

export interface UseNewsDataReturn {
  newsData: NewsResponse | undefined
  videoData: VideoResponse | undefined
  newsLoading: boolean
  videosLoading: boolean
  newsError: Error | null
  videosError: Error | null
  newsFetching: boolean
  videosFetching: boolean
  refetchNews: () => void
  refetchVideos: () => void
  handleForceRefresh: (activeTab: 'articles' | 'videos') => Promise<void>
}

const REFETCH_INTERVAL = 1000 * 60 * 15 // 15 minutes

const EMPTY_NEWS_RESPONSE: NewsResponse = {
  news: [], sources: [], cached_at: '', cache_expires_at: '',
  total_items: 0, page: 1, page_size: 50, total_pages: 1,
}

export function buildArticleQueryString(params: ArticleQueryParams): string {
  const qs = new URLSearchParams()
  qs.set('page', String(params.page))
  qs.set('page_size', String(params.pageSize))
  if (params.categories?.length) qs.set('categories', params.categories.join(','))
  if (params.sources?.length) qs.set('sources', params.sources.join(','))
  if (params.seen) qs.set('seen', params.seen)
  if (params.fullArticlesOnly) qs.set('full_articles_only', 'true')
  return qs.toString()
}

/**
 * Hook to fetch news articles and videos with caching.
 * Auto-refetch is suppressed when user is engaged (reading/listening).
 */
export const useNewsData = (options: UseNewsDataOptions): UseNewsDataReturn => {
  const isUserEngaged = options?.isUserEngaged ?? false
  const { articleParams } = options

  // Last non-empty article source list. The skipped-fetch EMPTY response
  // (articleParams null = the selection matches nothing) carries
  // sources: [] — without this the source filter pills vanish exactly when
  // the user deselects everything, while categories keep rendering from the
  // NEWS_CATEGORIES constant. The backend always returns the FULL
  // configured list on real fetches, so stashing the latest one is safe.
  const fullSourcesRef = useRef<NewsSource[]>([])

  const {
    data: newsData,
    isLoading: newsLoading,
    error: newsError,
    refetch: refetchNews,
    isFetching: newsFetching,
  } = useQuery<NewsResponse>({
    queryKey: ['crypto-news', articleParams],
    queryFn: async () => {
      if (!articleParams) {
        return { ...EMPTY_NEWS_RESPONSE, sources: fullSourcesRef.current }
      }
      const response = await authFetch(`/api/news/?${buildArticleQueryString(articleParams)}`)
      if (!response.ok) throw new Error('Failed to fetch news')
      const data: NewsResponse = await response.json()
      if (data.sources?.length) fullSourcesRef.current = data.sources
      return data
    },
    staleTime: 1000 * 60 * 15, // Consider fresh for 15 minutes
    gcTime: 1000 * 60 * 5, // Garbage collect 5 min after unmount (default is 5 min, explicit for clarity)
    refetchInterval: isUserEngaged ? false : REFETCH_INTERVAL,
    refetchOnWindowFocus: false,
    refetchOnReconnect: !isUserEngaged,
  })

  // Fetch video news
  const {
    data: videoData,
    isLoading: videosLoading,
    error: videosError,
    refetch: refetchVideos,
    isFetching: videosFetching,
  } = useQuery<VideoResponse>({
    queryKey: ['crypto-videos'],
    queryFn: async () => {
      const response = await authFetch('/api/news/videos')
      if (!response.ok) throw new Error('Failed to fetch videos')
      return response.json()
    },
    staleTime: 1000 * 60 * 15, // Consider fresh for 15 minutes
    refetchInterval: isUserEngaged ? false : REFETCH_INTERVAL,
    refetchOnWindowFocus: false,
    refetchOnReconnect: !isUserEngaged,
  })

  /**
   * Force refresh data by hitting the API with force_refresh flag
   */
  const handleForceRefresh = async (activeTab: 'articles' | 'videos') => {
    if (activeTab === 'articles') {
      await authFetch('/api/news/?force_refresh=true')
      refetchNews()
    } else {
      await authFetch('/api/news/videos?force_refresh=true')
      refetchVideos()
    }
  }

  return {
    newsData,
    videoData,
    newsLoading,
    videosLoading,
    newsError: newsError as Error | null,
    videosError: videosError as Error | null,
    newsFetching,
    videosFetching,
    refetchNews,
    refetchVideos,
    handleForceRefresh,
  }
}
