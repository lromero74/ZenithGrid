/**
 * Plain-language disclosure of every outside service the browser contacts
 * (and so sees the visitor's network address). Single rendering of
 * THIRD_PARTY_SERVICES for the preferences dialog and Settings.
 */
import { THIRD_PARTY_SERVICES } from './cookieCatalog'

export function ThirdPartyServicesList() {
  return (
    <div>
      <p className="text-xs text-slate-400 mb-2">
        These outside services are contacted directly by your browser, so each
        one can see your network (IP) address:
      </p>
      <ul aria-label="Third-party services" className="space-y-1 text-xs text-slate-300">
        {THIRD_PARTY_SERVICES.map((service) => (
          <li key={service.name}>
            <span className="font-medium text-slate-200">{service.name}</span>
            {' — '}
            <span className="text-slate-400">{service.when}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}
