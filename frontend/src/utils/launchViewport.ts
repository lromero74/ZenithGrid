// Only the installed iOS app exposes navigator.standalone. Keep measurements
// in this document so opening About after rotation still shows the cold start.
let launch = ''

export function prepareLaunchViewport() {
  if (!(navigator as Navigator & { standalone?: boolean }).standalone) return
  const shortEdge = Math.min(screen.width, screen.height)
  const missing = shortEdge - innerHeight
  launch = `Screen ${screen.width}×${screen.height} · launch ${innerWidth}×${innerHeight}`
  if (innerWidth <= innerHeight || shortEdge > 500 || missing < 1 || missing > 100) return

  // WebKit can reserve the portrait status bar outside the landscape page.
  // Ask for a new layout before React mounts, preserving the original scale.
  const viewport = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')
  if (!viewport?.content.includes('viewport-fit=cover')) return
  const original = viewport.content
  viewport.content = original.replace('viewport-fit=cover', 'viewport-fit=contain')
  // Separate the writes by a rendered frame so WebKit cannot coalesce them.
  requestAnimationFrame(() => {
    requestAnimationFrame(() => { viewport.content = original })
  })
  launch += ' · layout retry'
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
