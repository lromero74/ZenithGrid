/**
 * News-article API calls used by the article reader. Extracted from
 * ArticleReaderContext so the provider stays focused on playback state.
 */
import { authFetch } from '../../services/api'

/** Fetch an article's full text; null when unavailable. */
export async function fetchArticleContentText(url: string): Promise<string | null> {
  try {
    const response = await authFetch(`/api/news/article-content?url=${encodeURIComponent(url)}`)
    if (!response.ok) {
      throw new Error('Failed to fetch article')
    }
    const data = await response.json()
    if (data.success && data.content) {
      return data.content
    }
    return null
  } catch (err) {
    console.error('Failed to fetch article content:', err)
    return null
  }
}

/** Flag an article as having an issue (fire-and-forget). */
export function flagArticleIssueRequest(articleId: number | undefined, hasIssue = true): void {
  if (!articleId) return
  authFetch('/api/news/article-issue', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ article_id: articleId, has_issue: hasIssue }),
  }).catch(() => {})
}
