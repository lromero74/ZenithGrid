// Only the installed iOS app exposes navigator.standalone. Keep measurements
// in this document so opening About after rotation still shows the cold start.
let launch = ''

export function prepareLaunchViewport() {
  if (!(navigator as Navigator & { standalone?: boolean }).standalone) return
  const shortEdge = Math.min(screen.width, screen.height)
  launch = `Screen ${screen.width}×${screen.height} · launch ${innerWidth}×${innerHeight}`
  if (shortEdge > 500) return
  const viewport = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')
  if (!viewport?.content.includes('viewport-fit=cover')) return
  const original = viewport.content

  // iOS can report portrait at bootstrap even when the phone is horizontal.
  // Only watch startup. Stop before changing viewport-fit to avoid resize loops.
  const stopWatchingLaunch = () => {
    window.removeEventListener('resize', retryShortLandscape)
    window.visualViewport?.removeEventListener('resize', retryShortLandscape)
    window.clearTimeout(timeout)
  }
  const retryShortLandscape = () => {
    const missing = shortEdge - innerHeight
    if (innerWidth <= innerHeight || missing < 1 || missing > 100) return
    stopWatchingLaunch()
    launch += ' · layout retry'
    viewport.content = original.replace('viewport-fit=cover', 'viewport-fit=contain')
    // Separate the writes by a rendered frame so WebKit cannot coalesce them.
    requestAnimationFrame(() => {
      requestAnimationFrame(() => { viewport.content = original })
    })
  }
  const timeout = window.setTimeout(stopWatchingLaunch, 8000)
  window.addEventListener('resize', retryShortLandscape)
  window.visualViewport?.addEventListener('resize', retryShortLandscape)
  retryShortLandscape()
}

export function viewportSummary() {
  if (!launch) return ''
  const viewport = window.visualViewport
  const header = document.querySelector('.app-header > div')
  const y = header ? Math.round(header.getBoundingClientRect().top) : '–'
  const visual = viewport ? Math.round(viewport.height) : '–'
  const offset = viewport ? Math.round(viewport.offsetTop) : '–'
  return `${launch} · now ${innerWidth}×${innerHeight} · visible height ${visual} · offset ${offset} · header ${y}`
}
