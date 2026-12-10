/**
 * useNewsFilterState Hook
 *
 * Owns the raw filter/pagination SELECTION state (which categories/sources
 * are chosen, seen filter, current page) and its localStorage persistence.
 *
 * Deliberately does NOT depend on fetched news/video data: articles are now
 * fetched using this state (via ArticleQueryParams), so this hook must be
 * usable BEFORE that fetch happens. Source-toggle callbacks that need the
 * list of available source IDs live in useNewsFilters instead, which runs
 * after the fetch and can see newsData/videoData.
 */

import { useState, useEffect, useCallback } from 'react'
import { NEWS_CATEGORIES, SeenFilter } from '../../../types/newsTypes'
import type { NewsSource, VideoSource } from '../../../types/newsTypes'
import { pruneSelectedSourcesForCategories } from '../helpers'

export interface UseNewsFilterStateReturn {
  selectedSources: Set<string>
  sourceSelectAll: boolean
  setSelectedSources: (sources: Set<string>) => void
  setSourceSelectAll: (value: boolean) => void
  toggleAllSources: () => void
  allSourcesSelected: boolean
  selectedCategories: Set<string>
  toggleCategory: (category: string, sources?: NewsSource[]) => void
  toggleAllCategories: () => void
  allCategoriesSelected: boolean
  selectedVideoSources: Set<string>
  videoSourceSelectAll: boolean
  setSelectedVideoSources: (sources: Set<string>) => void
  setVideoSourceSelectAll: (value: boolean) => void
  toggleAllVideoSources: () => void
  allVideoSourcesSelected: boolean
  selectedVideoCategories: Set<string>
  toggleVideoCategory: (category: string, channels?: VideoSource[]) => void
  toggleAllVideoCategories: () => void
  allVideoCategoriesSelected: boolean
  seenFilter: SeenFilter
  setSeenFilter: (filter: SeenFilter) => void
  seenVideoFilter: SeenFilter
  setSeenVideoFilter: (filter: SeenFilter) => void
  fullArticlesOnly: boolean
  setFullArticlesOnly: (value: boolean) => void
  resetFilters: () => void
  currentPage: number
  setCurrentPage: (page: number | ((prev: number) => number)) => void
  videoPage: number
  setVideoPage: (page: number | ((prev: number) => number)) => void
}

const STORAGE_KEY = 'zenith-news-filters'

const validCategoryIds = new Set<string>(NEWS_CATEGORIES)

// Drop saved category IDs that no longer exist in NEWS_CATEGORIES
// (renames leave ghost names behind). Returns null when nothing valid
// remains so the caller falls back to the all-selected default.
function sanitizeSavedCategories(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null
  const kept = value.filter(
    (c): c is string => typeof c === 'string' && validCategoryIds.has(c),
  )
  return kept.length > 0 ? kept : null
}

function loadSavedFilters() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    return JSON.parse(raw)
  } catch {
    return null
  }
}

function saveFilters(state: Record<string, unknown>) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
  } catch { /* ignore quota errors */ }
}

export const useNewsFilterState = (): UseNewsFilterStateReturn => {
  const [saved] = useState(() => loadSavedFilters())

  const [selectedSources, setSelectedSources] = useState<Set<string>>(
    () => new Set(saved?.selectedSources?.length ? saved.selectedSources : [])
  )
  const [sourceSelectAll, setSourceSelectAll] = useState<boolean>(
    () => saved?.sourceSelectAll ?? (saved?.selectedSources?.length ? false : true)
  )
  const [selectedCategories, setSelectedCategories] = useState<Set<string>>(
    () => new Set(sanitizeSavedCategories(saved?.selectedCategories) ?? NEWS_CATEGORIES)
  )
  const [selectedVideoSources, setSelectedVideoSources] = useState<Set<string>>(
    () => new Set(saved?.selectedVideoSources?.length ? saved.selectedVideoSources : [])
  )
  const [videoSourceSelectAll, setVideoSourceSelectAll] = useState<boolean>(
    () => saved?.videoSourceSelectAll ?? (saved?.selectedVideoSources?.length ? false : true)
  )
  const [selectedVideoCategories, setSelectedVideoCategories] = useState<Set<string>>(
    () => new Set(sanitizeSavedCategories(saved?.selectedVideoCategories) ?? NEWS_CATEGORIES)
  )
  const [currentPage, setCurrentPage] = useState(saved?.currentPage ?? 1)
  const [videoPage, setVideoPage] = useState(saved?.videoPage ?? 1)
  const [seenFilter, setSeenFilter] = useState<SeenFilter>(saved?.seenFilter ?? 'all')
  const [seenVideoFilter, setSeenVideoFilter] = useState<SeenFilter>(saved?.seenVideoFilter ?? 'all')
  const [fullArticlesOnly, setFullArticlesOnly] = useState<boolean>(saved?.fullArticlesOnly ?? false)

  // Persist filter state to localStorage
  useEffect(() => {
    saveFilters({
      selectedSources: Array.from(selectedSources),
      sourceSelectAll,
      selectedCategories: Array.from(selectedCategories),
      selectedVideoSources: Array.from(selectedVideoSources),
      videoSourceSelectAll,
      selectedVideoCategories: Array.from(selectedVideoCategories),
      currentPage,
      videoPage,
      seenFilter,
      seenVideoFilter,
      fullArticlesOnly,
    })
  }, [selectedSources, sourceSelectAll, selectedCategories, selectedVideoSources, videoSourceSelectAll, selectedVideoCategories, currentPage, videoPage, seenFilter, seenVideoFilter, fullArticlesOnly])

  const allCategoriesSelected = selectedCategories.size === NEWS_CATEGORIES.length
  const allVideoCategoriesSelected = selectedVideoCategories.size === NEWS_CATEGORIES.length
  const allSourcesSelected = sourceSelectAll
  const allVideoSourcesSelected = videoSourceSelectAll

  const toggleCategory = useCallback((category: string, sources?: NewsSource[]) => {
    const deselecting = selectedCategories.has(category)
    const next = new Set(selectedCategories)
    if (deselecting) {
      next.delete(category)
    } else {
      next.add(category)
    }
    setSelectedCategories(next)
    // On deselect, drop selected sources whose own category left the set so
    // the selection always matches the visible pills. Selecting never
    // auto-selects sources. An empty set means "all categories", so the
    // last deselect keeps every source. Without the source list (pre-fetch)
    // there is nothing provable to drop.
    if (deselecting && !sourceSelectAll && sources && next.size > 0) {
      const pruned = pruneSelectedSourcesForCategories(selectedSources, next, sources)
      if (pruned.size !== selectedSources.size) setSelectedSources(pruned)
    }
    setCurrentPage(1)
  }, [selectedCategories, selectedSources, sourceSelectAll])

  const toggleAllCategories = useCallback(() => {
    setSelectedCategories(prev =>
      prev.size === NEWS_CATEGORIES.length ? new Set() : new Set(NEWS_CATEGORIES)
    )
    setCurrentPage(1)
  }, [])

  const toggleAllSources = useCallback(() => {
    setSourceSelectAll(prev => {
      if (prev) {
        setSelectedSources(new Set())
      }
      return !prev
    })
    setCurrentPage(1)
  }, [])

  const toggleVideoCategory = useCallback((category: string, channels?: VideoSource[]) => {
    const deselecting = selectedVideoCategories.has(category)
    const next = new Set(selectedVideoCategories)
    if (deselecting) {
      next.delete(category)
    } else {
      next.add(category)
    }
    setSelectedVideoCategories(next)
    // Video mirror of the article cascade above: deselecting a category
    // drops its channels, selecting never auto-selects, and an empty set
    // (all categories) keeps every channel.
    if (deselecting && !videoSourceSelectAll && channels && next.size > 0) {
      const pruned = pruneSelectedSourcesForCategories(
        selectedVideoSources, next, channels,
      )
      if (pruned.size !== selectedVideoSources.size) {
        setSelectedVideoSources(pruned)
      }
    }
    setVideoPage(1)
  }, [selectedVideoCategories, selectedVideoSources, videoSourceSelectAll])

  const toggleAllVideoCategories = useCallback(() => {
    setSelectedVideoCategories(prev =>
      prev.size === NEWS_CATEGORIES.length ? new Set() : new Set(NEWS_CATEGORIES)
    )
    setVideoPage(1)
  }, [])

  const toggleAllVideoSources = useCallback(() => {
    setVideoSourceSelectAll(prev => {
      if (prev) {
        setSelectedVideoSources(new Set())
      }
      return !prev
    })
    setVideoPage(1)
  }, [])

  // Restore every filter to its default in one click and drop the saved
  // blob, so the defaults stick on reload. The persist effect re-saves the
  // fresh defaults right after the removal.
  const resetFilters = useCallback(() => {
    try {
      localStorage.removeItem(STORAGE_KEY)
    } catch { /* ignore quota errors */ }
    setSelectedSources(new Set<string>())
    setSourceSelectAll(true)
    setSelectedCategories(new Set(NEWS_CATEGORIES))
    setSelectedVideoSources(new Set<string>())
    setVideoSourceSelectAll(true)
    setSelectedVideoCategories(new Set(NEWS_CATEGORIES))
    setSeenFilter('all')
    setSeenVideoFilter('all')
    setFullArticlesOnly(false)
    setCurrentPage(1)
    setVideoPage(1)
  }, [])

  return {
    selectedSources,
    sourceSelectAll,
    setSelectedSources,
    setSourceSelectAll,
    toggleAllSources,
    allSourcesSelected,
    selectedCategories,
    toggleCategory,
    toggleAllCategories,
    allCategoriesSelected,
    selectedVideoSources,
    videoSourceSelectAll,
    setSelectedVideoSources,
    setVideoSourceSelectAll,
    toggleAllVideoSources,
    allVideoSourcesSelected,
    selectedVideoCategories,
    toggleVideoCategory,
    toggleAllVideoCategories,
    allVideoCategoriesSelected,
    seenFilter,
    setSeenFilter,
    seenVideoFilter,
    setSeenVideoFilter,
    fullArticlesOnly,
    setFullArticlesOnly,
    resetFilters,
    currentPage,
    setCurrentPage,
    videoPage,
    setVideoPage,
  }
}
