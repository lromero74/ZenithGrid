/**
 * Cookie catalog — the required disclosures behind the consent UI.
 *
 * Only cookies the site actually causes to be set are listed. The app itself
 * sets no first-party cookies: auth tokens and UI preferences live in browser
 * local storage on the visitor's own device. Two external sources can set
 * cookies:
 * - Cloudflare (strictly necessary security cookies, set at the network edge
 *   before the page loads — they cannot be gated client-side, only disclosed).
 * - TradingView (functional embeds, loaded only when a chart is opened AND
 *   the visitor allows functional cookies).
 */

export interface CookieEntry {
  name: string
  provider: string
  purpose: string
  expiry: string
}

export interface CookieCategory {
  id: 'necessary' | 'functional'
  title: string
  description: string
  /** Necessary cookies are always on — the toggle is locked. */
  alwaysOn: boolean
  cookies: CookieEntry[]
}

export const COOKIE_CATEGORIES: CookieCategory[] = [
  {
    id: 'necessary',
    title: 'Strictly necessary',
    description:
      'Required for secure delivery of the site (bot management and rate ' +
      'limiting at the network edge). The site cannot function without these, ' +
      'so they are always on and cannot be switched off here. They are set ' +
      'before the page loads and are never used for tracking or advertising.',
    alwaysOn: true,
    cookies: [
      {
        name: '__cf_bm',
        provider: 'Cloudflare',
        purpose: 'Bot management — distinguishes real visitors from automated abuse.',
        expiry: 'About 30 minutes',
      },
      {
        name: '_cfuvid',
        provider: 'Cloudflare',
        purpose: 'Rate limiting and security enforcement across requests.',
        expiry: 'Session',
      },
    ],
  },
  {
    id: 'functional',
    title: 'Functional (embedded charts)',
    description:
      'Used only by the optional TradingView price charts. Nothing from ' +
      'TradingView loads — and no TradingView cookie is set — until a chart ' +
      'is opened and these cookies are allowed. The built-in lightweight ' +
      'charts keep working without them.',
    alwaysOn: false,
    cookies: [
      {
        name: 'Session and preference cookies set by TradingView',
        provider: 'TradingView (tradingview.com)',
        purpose:
          'Deliver the embedded interactive chart and remember its settings. ' +
          'Exact names are set by TradingView and may change.',
        expiry: 'Set by TradingView (session to persistent)',
      },
    ],
  },
]
