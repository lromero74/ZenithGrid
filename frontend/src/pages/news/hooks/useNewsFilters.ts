/**
 * useNewsFilters Hook
 *
 * Runs AFTER articles/videos have been fetched (needs newsData/videoData),
 * unlike useNewsFilterState which owns the raw selection state and must be
 * usable BEFORE the fetch (the fetch depends on that state).
 *
 * Responsible for:
 * - toggleSource/toggleVideoSource: need the full list of available source
 *   IDs (from newsData.sources/videoData.sources) to implement "deselect
 *   this one, keep everything else selected" from an initial select-all state.
 * - Video-side filtering + client-side pagination (videos are NOT
 *   server-paginated — the video count is small enough that this is fine;
 *   only articles got the server-side pagination treatment).
 * - Resetting to page 1 if the server reports fewer pages than the current
 *   one (e.g. a filter change while parked on a deep page).
 */

import { useEffect, useMemo } from 'react'
import { NewsResponse, VideoResponse, SeenFilter } from '../../../types/newsTypes'
import {
  filterVideosBySource,
  filterVideosByCategory,
  filterBySeen,
  paginateItems,
  calculateTotalPages,
  pruneSelectedSourcesForCategories,
  shouldResetPage,
} from '../helpers'

export interface UseNewsFiltersReturn {
  toggleSource: (source: string) => void
  toggleVideoSource: (source: string) => void
  filteredVideos: import('../../../types/newsTypes').VideoItem[]
  paginatedVideos: import('../../../types/newsTypes').VideoItem[]
  videoTotalPages: number
}

interface UseNewsFiltersProps {
  newsData: NewsResponse | undefined
  videoData: VideoResponse | undefined
  pageSize: number
  currentPage: number
  setCurrentPage: (page: number | ((prev: number) => number)) => void
  videoPage: number
  setVideoPage: (page: number | ((prev: number) => number)) => void
  selectedSources: Set<string>
  sourceSelectAll: boolean
  setSourceSelectAll: (value: boolean) => void
  setSelectedSources: (sources: Set<string>) => void
  selectedCategories: Set<string>
  videoSourceSelectAll: boolean
  setVideoSourceSelectAll: (value: boolean) => void
  selectedVideoSources: Set<string>
  setSelectedVideoSources: (sources: Set<string>) => void
  selectedVideoCategories: Set<string>
  seenVideoFilter: SeenFilter
}

export const useNewsFilters = ({
  newsData,
  videoData,
  pageSize,
  currentPage,
  setCurrentPage,
  videoPage,
  setVideoPage,
  selectedSources,
  sourceSelectAll,
  setSourceSelectAll,
  setSelectedSources,
  selectedCategories,
  videoSourceSelectAll,
  setVideoSourceSelectAll,
  selectedVideoSources,
  setSelectedVideoSources,
  selectedVideoCategories,
  seenVideoFilter,
}: UseNewsFiltersProps): UseNewsFiltersReturn => {
  const toggleSource = (sourceId: string) => {
    if (sourceSelectAll) {
      // Deselect this source: select all EXCEPT the clicked one
      const allIds = (newsData?.sources || []).map(s => s.id)
      setSourceSelectAll(false)
      setSelectedSources(new Set(allIds.filter(id => id !== sourceId)))
    } else {
      const next = new Set(selectedSources)
      if (next.has(sourceId)) {
        next.delete(sourceId)
      } else {
        next.add(sourceId)
      }
      setSelectedSources(next)
    }
    setCurrentPage(1)
  }

  const toggleVideoSource = (sourceId: string) => {
    if (videoSourceSelectAll) {
      const allIds = (videoData?.sources || []).map(s => s.id)
      setVideoSourceSelectAll(false)
      setSelectedVideoSources(new Set(allIds.filter(id => id !== sourceId)))
    } else {
      const next = new Set(selectedVideoSources)
      if (next.has(sourceId)) {
        next.delete(sourceId)
      } else {
        next.add(sourceId)
      }
      setSelectedVideoSources(next)
    }
    setVideoPage(1)
  }

  // Filter videos by selected categories, then source, then seen status
  const filteredVideos = useMemo(() => {
    const byCategory = filterVideosByCategory(videoData?.videos || [], selectedVideoCategories)
    const bySource = videoSourceSelectAll
      ? byCategory
      : selectedVideoSources.size === 0 ? [] : filterVideosBySource(byCategory, selectedVideoSources)
    return filterBySeen(bySource, seenVideoFilter)
  }, [videoData?.videos, selectedVideoCategories, selectedVideoSources, videoSourceSelectAll, seenVideoFilter])

  const videoTotalPages = useMemo(
    () => calculateTotalPages(filteredVideos.length, pageSize),
    [filteredVideos.length, pageSize]
  )

  const paginatedVideos = useMemo(
    () => paginateItems(filteredVideos, videoPage, pageSize),
    [filteredVideos, videoPage, pageSize]
  )

  // Self-heal stale persisted selections once the source lists arrive:
  // drop selected sources whose category is no longer selected. An empty
  // category set means "all", so the prune helper keeps everything. Each
  // setter only fires when something was actually dropped, so there is no
  // render loop and no extra fetch churn. Never auto-selects anything.
  useEffect(() => {
    if (!newsData || sourceSelectAll) return
    const pruned = pruneSelectedSourcesForCategories(
      selectedSources, selectedCategories, newsData.sources,
    )
    if (pruned.size !== selectedSources.size) setSelectedSources(pruned)
  }, [newsData, sourceSelectAll, selectedSources, selectedCategories,
    setSelectedSources])

  useEffect(() => {
    if (!videoData || videoSourceSelectAll) return
    const pruned = pruneSelectedSourcesForCategories(
      selectedVideoSources, selectedVideoCategories, videoData.sources,
    )
    if (pruned.size !== selectedVideoSources.size) {
      setSelectedVideoSources(pruned)
    }
  }, [videoData, videoSourceSelectAll, selectedVideoSources,
    selectedVideoCategories, setSelectedVideoSources])

  // Articles are paginated server-side — if a filter change leaves fewer
  // pages than where the user was parked, snap back to page 1.
  useEffect(() => {
    const totalPages = newsData?.total_pages ?? 1
    if (shouldResetPage(currentPage, totalPages)) {
      setCurrentPage(1)
    }
  }, [currentPage, newsData?.total_pages, setCurrentPage])

  useEffect(() => {
    if (shouldResetPage(videoPage, videoTotalPages)) {
      setVideoPage(1)
    }
  }, [videoPage, videoTotalPages, setVideoPage])

  return {
    toggleSource,
    toggleVideoSource,
    filteredVideos,
    paginatedVideos,
    videoTotalPages,
  }
}
