/**
 * Cookie catalog — the required disclosures behind the consent UI.
 *
 * Only cookies the site actually causes to be set are listed. The app itself
 * sets no first-party cookies: auth tokens and UI preferences live in browser
 * local storage on the visitor's own device. Two external sources can set
 * cookies:
 * - Cloudflare (strictly necessary security cookies, set at the network edge
 *   before the page loads — they cannot be gated client-side, only disclosed).
 * - TradingView and YouTube (functional embeds, loaded only when a chart or
 *   video is opened AND the visitor allows functional cookies).
 *
 * THIRD_PARTY_SERVICES separately discloses every outside service the
 * visitor's browser contacts directly — each one sees their network address,
 * cookies or not.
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
    title: 'Functional (embedded charts and videos)',
    description:
      'Used only by the optional TradingView price charts and YouTube news ' +
      'videos. Neither loads — and neither sets a cookie — until a chart or ' +
      'video is opened and these cookies are allowed. The built-in lightweight ' +
      'charts and everything else keep working without them.',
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
      {
        name: 'Playback and preference cookies set by YouTube',
        provider: 'YouTube (youtube.com)',
        purpose:
          'Play embedded news videos and remember player settings. Exact ' +
          'names are set by YouTube (Google) and may change.',
        expiry: 'Set by YouTube (session to persistent)',
      },
    ],
  },
]

export interface ThirdPartyService {
  name: string
  when: string
}

/**
 * Outside services the visitor's browser contacts directly. Each sees the
 * visitor's network (IP) address when it is contacted.
 */
export const THIRD_PARTY_SERVICES: ThirdPartyService[] = [
  {
    name: 'Cloudflare',
    when: 'Every visit — it delivers and protects the whole site.',
  },
  {
    name: 'YouTube (Google)',
    when:
      'When news video thumbnails are shown, and when a video plays ' +
      '(playback only after you allow functional cookies).',
  },
  {
    name: 'TradingView',
    when: 'Only when you open a TradingView chart and allow functional cookies.',
  },
  {
    name: 'News publishers',
    when:
      'When a news article image has not been cached by ZenithGrid yet, it ' +
      "loads from the publisher's own site.",
  },
]
