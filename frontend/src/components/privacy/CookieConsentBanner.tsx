/**
 * Cookie-consent banner + preferences modal.
 *
 * Shown before any non-essential cookie can be set: the app itself sets no
 * cookies, and the only non-essential sources (TradingView and YouTube
 * embeds) load exclusively behind this consent. Accept and reject carry
 * equal prominence and nothing is pre-ticked.
 */
import { useState } from 'react'
import { useCookieConsent } from './CookieConsentContext'
import { COOKIE_CATEGORIES } from './cookieCatalog'
import { ThirdPartyServicesList } from './ThirdPartyServicesList'

function Toggle({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: string
  checked: boolean
  disabled?: boolean
  onChange?: (next: boolean) => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange?.(!checked)}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
        checked ? 'bg-blue-600' : 'bg-slate-600'
      } ${disabled ? 'cursor-not-allowed opacity-70' : 'cursor-pointer'}`}
    >
      <span
        className={`inline-block h-4 w-4 rounded-full bg-white transition-transform ${
          checked ? 'translate-x-4' : 'translate-x-0.5'
        }`}
      />
    </button>
  )
}

function PreferencesModal({ onClose }: { onClose: () => void }) {
  const { choices, saveChoices, acceptAll } = useCookieConsent()
  const [functional, setFunctional] = useState(choices.functional)

  return (
    <div
      className="fixed inset-0 modal-viewport bg-black/60 flex items-center justify-center z-50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Cookie preferences"
      onClick={onClose}
    >
      <div
        className="bg-slate-800 rounded-lg border border-slate-700 max-w-2xl w-full max-h-[90vh] overflow-y-auto p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="text-lg font-semibold text-white mb-2">Cookie preferences</h2>
        <p className="text-sm text-slate-400 mb-4">
          ZenithGrid itself sets no cookies — sign-in and display settings stay
          in your browser&apos;s local storage on your own device. Cookies come
          only from the sources below. Your choice is remembered on this device
          and can be changed anytime in Settings → Privacy &amp; cookies.
        </p>

        <div className="space-y-4">
          {COOKIE_CATEGORIES.map((category) => (
            <div key={category.id} className="bg-slate-900/60 rounded-lg border border-slate-700/60 p-4">
              <div className="flex items-center justify-between gap-3 mb-1">
                <h3 className="text-sm font-semibold text-white">{category.title}</h3>
                {category.alwaysOn ? (
                  <span className="flex items-center gap-2 text-xs text-slate-400">
                    Always on
                    <Toggle label="Strictly necessary cookies" checked disabled />
                  </span>
                ) : (
                  <Toggle
                    label="Functional cookies"
                    checked={functional}
                    onChange={setFunctional}
                  />
                )}
              </div>
              <p className="text-xs text-slate-400 mb-3">{category.description}</p>
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-slate-500">
                    <th className="font-medium pb-1 pr-2">Cookie</th>
                    <th className="font-medium pb-1 pr-2">Provider</th>
                    <th className="font-medium pb-1 pr-2">Purpose</th>
                    <th className="font-medium pb-1">Keeps for</th>
                  </tr>
                </thead>
                <tbody>
                  {category.cookies.map((cookie) => (
                    <tr key={cookie.name} className="border-t border-slate-700/50 text-slate-300">
                      <td className="py-1.5 pr-2 font-mono text-[11px]">{cookie.name}</td>
                      <td className="py-1.5 pr-2">{cookie.provider}</td>
                      <td className="py-1.5 pr-2 text-slate-400">{cookie.purpose}</td>
                      <td className="py-1.5 text-slate-400 whitespace-nowrap">{cookie.expiry}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>

        <div className="mt-4 border-t border-slate-700 pt-4">
          <ThirdPartyServicesList />
        </div>

        <div className="flex flex-wrap justify-end gap-2 mt-5">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 rounded bg-slate-700 text-slate-300 hover:bg-slate-600 text-sm"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => saveChoices({ functional })}
            className="px-4 py-2 rounded bg-slate-700 text-slate-300 hover:bg-slate-600 text-sm font-medium"
          >
            Save choices
          </button>
          <button
            type="button"
            onClick={acceptAll}
            className="px-4 py-2 rounded bg-blue-600 text-white hover:bg-blue-500 text-sm font-medium"
          >
            Accept all
          </button>
        </div>
      </div>
    </div>
  )
}

export function CookieConsentBanner() {
  const {
    status,
    acceptAll,
    rejectNonEssential,
    preferencesOpen,
    setPreferencesOpen,
  } = useCookieConsent()

  return (
    <>
      {status === 'unknown' && !preferencesOpen && (
        <div
          role="region"
          aria-label="Cookie consent"
          className="fixed bottom-0 safe-bottom-banner inset-x-0 z-40 bg-slate-900/95 border-t border-slate-700 px-4 py-3"
        >
          <div className="max-w-6xl mx-auto flex flex-col sm:flex-row sm:items-center gap-3">
            <p className="text-xs text-slate-300 flex-1">
              We use strictly-necessary security cookies to deliver the site,
              and optional functional cookies only for embedded TradingView
              charts and YouTube videos. Nothing non-essential loads until you
              allow it.{' '}
              <button
                type="button"
                onClick={() => setPreferencesOpen(true)}
                className="underline text-slate-200 hover:text-white"
              >
                Learn more
              </button>
            </p>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setPreferencesOpen(true)}
                className="px-3 py-1.5 rounded text-xs text-slate-300 hover:text-white hover:bg-slate-700"
              >
                Customize
              </button>
              <button
                type="button"
                onClick={rejectNonEssential}
                className="px-3 py-1.5 rounded text-xs font-medium bg-slate-700 text-slate-200 hover:bg-slate-600"
              >
                Reject non-essential
              </button>
              <button
                type="button"
                onClick={acceptAll}
                className="px-3 py-1.5 rounded text-xs font-medium bg-blue-600 text-white hover:bg-blue-500"
              >
                Accept all
              </button>
            </div>
          </div>
        </div>
      )}
      {preferencesOpen && (
        <PreferencesModal onClose={() => setPreferencesOpen(false)} />
      )}
    </>
  )
}
