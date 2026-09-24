/**
 * Settings → Privacy & cookies: current consent status, a way back into the
 * preferences, and revocation of the functional grant with an explicit
 * warning about what stops working.
 */
import { useCookieConsent } from './CookieConsentContext'
import { useConfirm } from '../../contexts/ConfirmContext'
import { useNotifications } from '../../contexts/NotificationContext'
import { ThirdPartyServicesList } from './ThirdPartyServicesList'

export function PrivacyCookiesSection() {
  const { status, choices, decidedAt, setPreferencesOpen, withdrawFunctional } = useCookieConsent()
  const confirm = useConfirm()
  const { addToast } = useNotifications()

  const statusLabel =
    status === 'unknown'
      ? 'Not decided yet'
      : choices.functional
        ? 'Allowed'
        : 'Rejected'

  const handleWithdraw = async () => {
    const ok = await confirm({
      title: 'Withdraw functional cookie consent?',
      message:
        'TradingView price charts and YouTube news videos will stop loading ' +
        'until you allow them again — you will see a consent prompt instead.\n\n' +
        'Your login session, bots, deals, and everything else keep working. ' +
        'Strictly-necessary security cookies cannot be withdrawn: the site ' +
        'cannot function without them.',
      variant: 'warning',
      confirmLabel: 'Withdraw consent',
    })
    if (!ok) return
    withdrawFunctional()
    addToast({
      type: 'info',
      title: 'Consent withdrawn',
      message:
        'TradingView charts and YouTube videos are blocked until you allow ' +
        'functional cookies again.',
    })
  }

  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-1">
        <p className="text-sm font-medium text-white">Functional cookies</p>
        <span className="text-xs text-slate-400">
          {statusLabel}
          {decidedAt ? ` · decided ${new Date(decidedAt).toLocaleDateString()}` : ''}
        </span>
      </div>
      <p className="text-xs text-slate-400 mb-3">
        ZenithGrid itself sets no cookies. Functional cookies come only from the
        optional TradingView charts and YouTube videos. Strictly-necessary
        security cookies are always on — the site cannot be delivered without
        them. Your choice is remembered on this device.
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => setPreferencesOpen(true)}
          className="px-3 py-1.5 rounded bg-slate-700 hover:bg-slate-600 text-slate-200 text-xs font-medium transition-colors"
        >
          Cookie preferences
        </button>
        {status === 'decided' && choices.functional && (
          <button
            type="button"
            onClick={handleWithdraw}
            className="px-3 py-1.5 rounded bg-red-600/20 hover:bg-red-600/40 text-red-400 hover:text-red-300 border border-red-500/30 text-xs font-medium transition-colors"
          >
            Withdraw functional consent
          </button>
        )}
      </div>
      <div className="mt-4">
        <ThirdPartyServicesList />
      </div>
    </div>
  )
}
