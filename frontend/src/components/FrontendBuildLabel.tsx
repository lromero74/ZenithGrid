import { useBuildInfo } from '../hooks/useBuildInfo'

// Subtle slate label shown next to the backend version in the app header so
// a stale tab can't mislead: this is the frontend build actually running.
// Renders nothing while loading; an honest fallback when build-info is absent.
export function FrontendBuildLabel() {
  const { buildInfo, failed } = useBuildInfo()

  if (buildInfo) {
    const title = `Frontend build ${buildInfo.tag} (${buildInfo.sha}, ${buildInfo.date.slice(0, 10)}${buildInfo.dirty ? ', dirty' : ''})`
    return (
      <span className="text-slate-500" title={title}>
        {' '}· UI {buildInfo.tag} ({buildInfo.sha})
      </span>
    )
  }

  if (failed) {
    return (
      <span className="text-slate-500" title="Frontend build info unavailable">
        {' '}· UI unknown
      </span>
    )
  }

  return null
}
