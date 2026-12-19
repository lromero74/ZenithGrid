import { lazy, Suspense, useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Routes, Route, useLocation, Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { Activity, Settings as SettingsIcon, TrendingUp, Bot, BarChart3, Wallet, History, Newspaper, LogOut, AlertTriangle, X, Sun, Snowflake, Leaf, Sprout, Truck, FileText, Gamepad2, MessageSquare, Users, Shield, FlaskConical } from 'lucide-react'
import { useMarketSeason } from './hooks/useMarketSeason'
import { useAccountValueSummary } from './hooks/useAccountValueSummary'
import { useMarketPrice } from './hooks/useMarketPrice'
import { useIsAdmin, useHasPermission } from './hooks/usePermission'
import { positionsApi } from './services/api'
import { AccountSwitcher } from './components/account/AccountSwitcher'
import { PendingInvitationsPopover } from './components/sharing/PendingInvitationsPopover'
import { ShadowModeBanner } from './components/sharing/ShadowModeBanner'
import { MaintenanceNotice } from './components/MaintenanceNotice'
import { PaperTradingToggle } from './components/account/PaperTradingToggle'
import { AddAccountModal } from './components/account/AddAccountModal'
import { LoadingSpinner } from './components/shared/LoadingSpinner'
import { AppNavLink } from './components/shared/AppNavLink'
import { NotificationProvider } from './contexts/NotificationProvider'
import { useNotificationsOptional } from './contexts/NotificationContext'
import { ConfirmProvider } from './contexts/ConfirmProvider'
import { VideoPlayerProvider } from './contexts/VideoPlayerProvider'
import { ArticleReaderProvider } from './contexts/ArticleReaderContext'
import { AccountProvider } from './contexts/AccountProvider'
import { useAccount, useAccountOptional } from './contexts/AccountContext'
import { AuthProvider } from './contexts/AuthProvider'
import { useAuth } from './contexts/AuthContext'
import { BrandProvider } from './contexts/BrandProvider'
import { SystemConfigProvider } from './contexts/SystemConfigProvider'
import { useSystemConfig } from './contexts/SystemConfigContext'
import { useBrand } from './contexts/BrandContext'
import { ThemeProvider } from './contexts/ThemeProvider'
import { MiniPlayer } from './components/news/MiniPlayer'
import { ArticleReaderMiniPlayer } from './components/news/ArticleReaderMiniPlayer'
import { RiskDisclaimer } from './components/shared/RiskDisclaimer'
import { AboutModal } from './components/AboutModal'
import { FrontendBuildLabel } from './components/FrontendBuildLabel'
import { DonationModal } from './components/DonationModal'
import { shouldShowDonationModal } from './components/donationSchedule'
import { EmailVerificationPending } from './components/auth/EmailVerificationPending'
import { MFAEncouragement, MFA_DISMISSED_KEY } from './components/auth/MFAEncouragement'
import { SessionLimitsNotice } from './components/settings/SessionLimitsNotice'
import { DemoLogin } from './components/auth/DemoLogin'
import { useUnreadCounts } from './pages/games/hooks/useChat'
import { VerifyEmail } from './components/auth/VerifyEmail'
import { ResetPassword } from './components/auth/ResetPassword'
import MFAEmailVerify from './components/auth/MFAEmailVerify'
import { AcceptInvite } from './pages/AcceptInvite'
import Login from './pages/Login'
import { CookieConsentProvider } from './components/privacy/CookieConsentProvider'
import { CookieConsentBanner } from './components/privacy/CookieConsentBanner'
import { markStartupMilestone } from './utils/startupPerformance'

// App version - fetched from backend API at runtime (avoids Vite cache issues)

// Lazy load pages for faster initial render
// Dashboard is eager-loaded since it's the landing page
import Dashboard from './pages/Dashboard'

// Wrap lazy imports to auto-reload when chunks are missing after a deploy
function lazyWithReload(factory: () => Promise<{ default: React.ComponentType }>) {
  return lazy(() =>
    factory().catch(() => {
      window.location.reload()
      return new Promise(() => {}) // never resolves — reload takes over
    })
  )
}

const routeImporters: Record<string, () => Promise<{ default: React.ComponentType }>> = {
  '/settings': () => import('./pages/Settings'),
  '/positions': () => import('./pages/Positions'),
  '/history': () => import('./pages/ClosedPositions'),
  '/bots': () => import('./pages/Bots'),
  '/charts': () => import('./pages/Charts'),
  '/perps-backtest': () => import('./pages/PerpsBacktest'),
  '/portfolio': () => import('./pages/Portfolio'),
  '/news': () => import('./pages/News'),
  '/reports': () => import('./pages/Reports'),
  '/games': () => import('./pages/Games'),
  '/social': () => import('./pages/Social'),
  '/chat': () => import('./pages/Chat'),
  '/admin': () => import('./pages/Admin'),
}

// Start the direct route download while auth/account state hydrates. This
// removes a serial chunk-request waterfall on production hard refreshes.
const initialRouteImporter = Object.entries(routeImporters).find(([path]) =>
  window.location.pathname === path || window.location.pathname.startsWith(`${path}/`)
)?.[1]
if (import.meta.env.PROD && initialRouteImporter) {
  void initialRouteImporter().catch(() => undefined)
}

const Settings = lazyWithReload(routeImporters['/settings'])
const Positions = lazyWithReload(routeImporters['/positions'])
const ClosedPositions = lazyWithReload(routeImporters['/history'])
const Bots = lazyWithReload(routeImporters['/bots'])
const Charts = lazyWithReload(routeImporters['/charts'])
const PerpsBacktest = lazyWithReload(routeImporters['/perps-backtest'])
const Portfolio = lazyWithReload(routeImporters['/portfolio'])
const News = lazyWithReload(routeImporters['/news'])
const Reports = lazyWithReload(routeImporters['/reports'])
const Games = lazyWithReload(routeImporters['/games'])
const Social = lazyWithReload(routeImporters['/social'])
const Chat = lazyWithReload(routeImporters['/chat'])
const Admin = lazyWithReload(routeImporters['/admin'])

// Main App content (shown when authenticated)
function AppContent() {
  const location = useLocation()
  const navigate = useNavigate()
  const { selectedAccount } = useAccount()
  const { user, logout } = useAuth()
  const { brand } = useBrand()
  const isAdmin = useIsAdmin()
  const [showAddAccountModal, setShowAddAccountModal] = useState(false)
  const [showLogoutConfirm, setShowLogoutConfirm] = useState(false)
  const [showAboutModal, setShowAboutModal] = useState(false)
  const [showDonationModal, setShowDonationModal] = useState(false)
  const [appVersion, setAppVersion] = useState<string>('...')
  const [latestVersion, setLatestVersion] = useState<string | null>(null)
  const [updateAvailable, setUpdateAvailable] = useState(false)
  const { summary: accountValueSummary } = useAccountValueSummary({ selectedAccount })

  useEffect(() => {
    markStartupMilestone(`shell-ready:${location.pathname}`)
  }, [location.pathname])

  // Get market season for header display
  const { seasonInfo, headerGradient } = useMarketSeason()

  // Games/Chat/Social are multi-user features, not meaningful for the
  // compiled binary distribution's single-person local trading tool. See
  // docs/PRPs/executable-licensing.md's "Product Scope Decision" section.
  const { singleUserMode } = useSystemConfig()

  // Chat unread badge for Social nav — only for users with chat access (demo accounts lack it)
  const canChat = useHasPermission('social:chat') && !singleUserMode
  const { data: chatUnreadCounts } = useUnreadCounts(canChat)
  const totalChatUnread = chatUnreadCounts
    ? Object.values(chatUnreadCounts).reduce((sum, n) => sum + n, 0)
    : 0

  // Fetch version from backend root endpoint (runs once on app load)
  // Periodic version checking + toast is handled by NotificationContext
  useEffect(() => {
    fetch('/api/')
      .then(res => res.json())
      .then(data => {
        setAppVersion(data.version || 'dev')
        setLatestVersion(data.latest_version || null)
        setUpdateAvailable(data.update_available || false)
      })
      .catch(() => setAppVersion('dev'))
  }, [])

  // Auto-show donation modal once per month (after 5s delay)
  useEffect(() => {
    if (!shouldShowDonationModal()) return
    const timer = setTimeout(() => setShowDonationModal(true), 5000)
    return () => clearTimeout(timer)
  }, [])

  // Track last seen count for closed positions - from user profile (no extra API call)
  const lastSeenClosedCount = user?.last_seen_history_count || 0

  // Defer non-critical API calls until after initial render
  const [deferredQueriesEnabled, setDeferredQueriesEnabled] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setDeferredQueriesEnabled(true), 2000) // Enable after 2s
    return () => clearTimeout(timer)
  }, [])

  const totalBtcValue = accountValueSummary?.total_btc_value || 0
  const totalUsdValue = accountValueSummary?.total_usd_value || 0

  // Fetch BTC/USD price directly from market data (not calculated from portfolio)
  // This ensures correct price display regardless of paper trading balances
  const { price: btcUsdPrice } = useMarketPrice({ productId: 'BTC-USD' })
  const usdBtcPrice = btcUsdPrice > 0 ? 1 / btcUsdPrice : 0

  const { price: ethUsdPrice } = useMarketPrice({ productId: 'ETH-USD' })
  const usdEthPrice = ethUsdPrice > 0 ? 1 / ethUsdPrice : 0

  // Fetch closed positions to count history items (deferred)
  const { data: closedPositions = [] } = useQuery({
    queryKey: ['closed-positions-badge', selectedAccount?.id],
    queryFn: () => positionsApi.getAll('closed', 100, selectedAccount?.id),
    refetchInterval: 60000,
    enabled: deferredQueriesEnabled,
  })

  // Badge: unseen closed positions
  const currentClosedCount = closedPositions.length
  const newHistoryItemsCount = Math.max(0, currentClosedCount - lastSeenClosedCount)

  return (
    <NotificationProvider>
    <PaperNotificationBridge />
    <ConfirmProvider>
    <VideoPlayerProvider>
    <ArticleReaderProvider>
    {/* overflow-x-clip prevents sideways page scroll when an element bleeds past
        the viewport (e.g. PriceBar edge labels overhang via translateX(-50%)).
        `clip` (not `hidden`) keeps the sticky header working — it doesn't create
        a scroll container the way overflow-x:hidden would. */}
    <div className="min-h-screen bg-slate-900 text-white overflow-x-clip">
      {/* Header */}
      <header className="app-header sticky top-0 z-50 bg-slate-800">
        <div className={`border-b border-slate-700 bg-gradient-to-r ${headerGradient} transition-colors duration-1000`}>
          <div className="container mx-auto px-4 sm:px-6 py-3 sm:py-4">
            {/* Desktop layout (full multi-column header only once it fits — below
                lg the dense desktop header overflows landscape phones/tablets;
                secondary blocks — season, BTC/ETH prices — join at 2xl with
                the nav labels so laptop widths keep the account block and
                Sign Out on-screen. The container caps at 1536px even on
                wider viewports (content 1488px at 2xl, 1232px at xl, 976px
                at lg), so the row is budgeted against those widths: the
                brand block is capped and its tagline truncates first, the
                version sits on its own line so the brand width is the
                widest single line rather than tagline + version, and the
                right cluster shrinks through the capped account switcher
                while the account block and Sign Out never shrink) */}
            <div className="hidden lg:flex flex-row items-center justify-between gap-4">
              {/* Brand text stack: title / tagline / version, one per line.
                  The version is never inline on the tagline line: inline,
                  the brand floor was logo + tagline + version (~420px) and
                  the row overflowed the 1536px container, clipping Sign
                  Out. Stacked, the brand floor is logo + version (~229px)
                  and the cap keeps the tagline as the shock absorber. */}
              <div className="flex items-center space-x-3 min-w-0 max-w-[18rem]">
                <Truck className="w-8 h-8 text-theme-primary shrink-0" />
                <div className="min-w-0">
                  <h1 className="text-2xl font-bold truncate">{brand.shortName}</h1>
                  <p className="text-sm text-slate-400 truncate">{brand.tagline}</p>
                  {/* Version on its own line, nowrap so it stays legible;
                      the row wraps so an "update available" note drops
                      below instead of widening the brand block. */}
                  <div className="flex flex-wrap items-baseline gap-x-1.5 text-sm">
                    <button
                      onClick={() => setShowAboutModal(true)}
                      className={`${updateAvailable ? 'text-yellow-500' : 'text-slate-500'} hover:text-blue-400 hover:underline transition-colors cursor-pointer whitespace-nowrap shrink-0`}
                      title="Click to view changelog"
                    >
                      {appVersion}
                      <FrontendBuildLabel />
                    </button>
                    {updateAvailable && (
                      <button
                        onClick={() => setShowAboutModal(true)}
                        className="text-green-400 hover:text-green-300 hover:underline transition-colors cursor-pointer whitespace-nowrap shrink-0"
                        title={`Latest: ${latestVersion} - Click to view changelog`}
                      >
                        ({latestVersion} available)
                      </button>
                    )}
                  </div>
                </div>
              </div>

              {/* Market Season Indicator - desktop standalone */}
              {seasonInfo && (
                <div className={`hidden 2xl:flex items-center space-x-1.5 px-3 py-2 mr-2 shrink-0 rounded-lg border h-[38px] ${
                  seasonInfo.season === 'accumulation' ? 'bg-pink-900/30 border-pink-700/50' :
                  seasonInfo.season === 'bull' ? 'bg-green-900/30 border-green-700/50' :
                  seasonInfo.season === 'distribution' ? 'bg-orange-900/30 border-orange-700/50' :
                  'bg-blue-900/30 border-blue-700/50'
                }`} title={`${seasonInfo.subtitle}: ${seasonInfo.description}`}>
                  {seasonInfo.season === 'accumulation' && <Sprout className="w-4 h-4 text-pink-400" />}
                  {seasonInfo.season === 'bull' && <Sun className="w-4 h-4 text-green-400" />}
                  {seasonInfo.season === 'distribution' && <Leaf className="w-4 h-4 text-orange-400" />}
                  {seasonInfo.season === 'bear' && <Snowflake className="w-4 h-4 text-blue-400" />}
                  <span className={`text-sm font-medium ${seasonInfo.color}`}>{seasonInfo.name}</span>
                </div>
              )}

              {/* Right cluster shrinks through the capped account switcher
                  (min-w-0 chain) so the account block and Sign Out at the
                  end of the row can never be pushed off-screen. */}
              <div className="flex items-center gap-3 xl:gap-4 2xl:gap-5 min-w-0">
                {/* Season - tablet only (sm to lg) */}
                {seasonInfo && (
                  <div className={`flex lg:hidden items-center space-x-1.5 px-3 py-2 rounded-lg border ${
                    seasonInfo.season === 'accumulation' ? 'bg-pink-900/30 border-pink-700/50' :
                    seasonInfo.season === 'bull' ? 'bg-green-900/30 border-green-700/50' :
                    seasonInfo.season === 'distribution' ? 'bg-orange-900/30 border-orange-700/50' :
                    'bg-blue-900/30 border-blue-700/50'
                  }`} title={`${seasonInfo.subtitle}: ${seasonInfo.description}`}>
                    {seasonInfo.season === 'accumulation' && <Sprout className="w-4 h-4 text-pink-400" />}
                    {seasonInfo.season === 'bull' && <Sun className="w-4 h-4 text-green-400" />}
                    {seasonInfo.season === 'distribution' && <Leaf className="w-4 h-4 text-orange-400" />}
                    {seasonInfo.season === 'bear' && <Snowflake className="w-4 h-4 text-blue-400" />}
                    <span className={`text-sm font-medium ${seasonInfo.color}`}>{seasonInfo.name}</span>
                  </div>
                )}
                <PaperTradingToggle />
                <div className="hidden md:block min-w-0">
                  <AccountSwitcher
                    onAddAccount={() => setShowAddAccountModal(true)}
                    onManageAccounts={() => navigate('/settings')}
                  />
                </div>
                <div className="hidden 2xl:block text-right shrink-0">
                  <p className="text-xs text-slate-400">BTC Price</p>
                  <p className="text-sm font-medium text-orange-400">
                    ${btcUsdPrice.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                  </p>
                  <p className="text-xs text-slate-500">
                    {usdBtcPrice.toFixed(8)} BTC/USD
                  </p>
                </div>
                <div className="hidden 2xl:block text-right shrink-0">
                  <p className="text-xs text-slate-400">ETH Price</p>
                  <p className="text-sm font-medium text-blue-400">
                    ${ethUsdPrice.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                  </p>
                  <p className="text-xs text-slate-500">
                    {usdEthPrice.toFixed(8)} ETH/USD
                  </p>
                </div>
                <div className="text-right shrink-0">
                  <p className="text-sm text-slate-400">Account Value</p>
                  {!accountValueSummary ? (
                    <>
                      <div className="h-7 w-32 bg-slate-700 rounded animate-pulse ml-auto" />
                      <div className="h-5 w-16 bg-slate-700 rounded animate-pulse ml-auto mt-1" />
                    </>
                  ) : (
                    <>
                      <p className="text-xl font-bold text-blue-400">
                        {totalBtcValue.toFixed(6)} BTC
                      </p>
                      <p className="text-sm text-green-400">
                        ${totalUsdValue.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </p>
                      {accountValueSummary.is_stale && (
                        <p className="text-[11px] text-slate-500">
                          {accountValueSummary.is_refreshing ? 'Refreshing...' : 'Using recent snapshot'}
                        </p>
                      )}
                    </>
                  )}
                </div>
                <div className="flex items-center space-x-2 pl-4 border-l border-slate-600 shrink-0">
                  <div className="text-right">
                    <p className="text-xs text-slate-400">Logged in as</p>
                    <p className="text-sm text-slate-200 truncate max-w-[10rem]">{user?.display_name || user?.email}</p>
                  </div>
                  <button
                    onClick={() => setShowLogoutConfirm(true)}
                    className="flex items-center gap-1.5 px-2 py-2 text-slate-400 hover:text-red-400 hover:bg-slate-700 rounded-lg transition-colors shrink-0"
                    title="Sign Out"
                    aria-label="Sign Out"
                  >
                    <LogOut className="w-5 h-5" />
                    <span className="hidden 2xl:inline text-sm">Sign Out</span>
                  </button>
                </div>
              </div>
            </div>

            {/* Compact layout — phones and landscape phones / small tablets (< lg) */}
            <div className="flex lg:hidden flex-col gap-2">
              {/* Row 1: Brand left, Account Value right */}
              <div className="flex items-center justify-between">
                <div className="flex items-center space-x-2">
                  <Truck className="w-6 h-6 text-theme-primary" />
                  <div>
                    <h1 className="text-lg font-bold leading-tight">{brand.shortName}</h1>
                    <button
                      onClick={() => setShowAboutModal(true)}
                      className={`text-[10px] ${updateAvailable ? 'text-yellow-500' : 'text-slate-500'} hover:text-blue-400 transition-colors whitespace-nowrap`}
                      title="Click to view changelog"
                    >
                      {appVersion}
                      <FrontendBuildLabel />
                      {updateAvailable && (
                        <span className="ml-1 text-green-400">
                          → {latestVersion}
                        </span>
                      )}
                    </button>
                  </div>
                </div>
                <div className="text-right">
                  <p className="text-[10px] text-slate-400 leading-tight">Account Value</p>
                  {!accountValueSummary ? (
                    <>
                      <div className="h-5 w-28 bg-slate-700 rounded animate-pulse ml-auto" />
                      <div className="h-4 w-14 bg-slate-700 rounded animate-pulse ml-auto mt-0.5" />
                    </>
                  ) : (
                    <>
                      <p className="text-base font-bold text-blue-400 leading-tight">
                        {totalBtcValue.toFixed(6)} BTC
                      </p>
                      <p className="text-xs text-green-400 leading-tight">
                        ${totalUsdValue.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </p>
                      {accountValueSummary.is_stale && (
                        <p className="text-[9px] text-slate-500 leading-tight">
                          {accountValueSummary.is_refreshing ? 'Refreshing...' : 'Recent snapshot'}
                        </p>
                      )}
                    </>
                  )}
                </div>
              </div>

              {/* Row 2: Controls bar — evenly spaced, equal-height pills */}
              <div className="flex items-stretch justify-between gap-1.5 pt-1.5 border-t border-slate-700/50">
                {/* Season */}
                {seasonInfo && (
                  <div className={`flex items-center space-x-1 px-2 rounded-lg border ${
                    seasonInfo.season === 'accumulation' ? 'bg-pink-900/30 border-pink-700/50' :
                    seasonInfo.season === 'bull' ? 'bg-green-900/30 border-green-700/50' :
                    seasonInfo.season === 'distribution' ? 'bg-orange-900/30 border-orange-700/50' :
                    'bg-blue-900/30 border-blue-700/50'
                  }`} title={`${seasonInfo.subtitle}: ${seasonInfo.description}`}>
                    {seasonInfo.season === 'accumulation' && <Sprout className="w-3.5 h-3.5 text-pink-400" />}
                    {seasonInfo.season === 'bull' && <Sun className="w-3.5 h-3.5 text-green-400" />}
                    {seasonInfo.season === 'distribution' && <Leaf className="w-3.5 h-3.5 text-orange-400" />}
                    {seasonInfo.season === 'bear' && <Snowflake className="w-3.5 h-3.5 text-blue-400" />}
                    <span className={`text-[11px] font-medium ${seasonInfo.color}`}>{seasonInfo.name}</span>
                  </div>
                )}

                {/* Paper/Live Toggle */}
                <PaperTradingToggle />

                {/* Pending account invitations badge */}
                <PendingInvitationsPopover onNavigate={(path) => navigate(path)} />

                {/* Account Switcher */}
                <AccountSwitcher
                  onAddAccount={() => setShowAddAccountModal(true)}
                  onManageAccounts={() => navigate('/settings')}
                />

                {/* Logout */}
                <button
                  onClick={() => setShowLogoutConfirm(true)}
                  className="flex items-center px-2 text-slate-400 hover:text-red-400 bg-slate-700 hover:bg-slate-600 rounded-lg border border-slate-600 transition-colors"
                  title="Sign Out"
                  aria-label="Sign Out"
                >
                  <LogOut className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          </div>
        </div>

        {/* Shadow Mode Indicator */}
        {selectedAccount?.membership_role === 'shadow' && (
          <ShadowModeBanner accountName={selectedAccount.name} ownerName={selectedAccount.shared_by} />
        )}

        {/* Paper Trading Mode Indicator */}
        {selectedAccount?.is_paper_trading && (
          <div className="bg-yellow-900/50 border-b border-yellow-600/50">
            <div className="container mx-auto px-4 sm:px-6 py-2">
              <div className="flex items-center justify-center space-x-2 text-yellow-200">
                <AlertTriangle className="w-5 h-5" />
                <span className="text-sm font-medium">
                  Paper Trading Mode - All trades are simulated
                </span>
                <AlertTriangle className="w-5 h-5" />
              </div>
            </div>
          </div>
        )}

        {/* Coinbase Maintenance Indicator (runner + once-per-episode modal) */}
        <MaintenanceNotice />

        {/* Navigation */}
        <nav className="bg-slate-800 border-b border-slate-700 overflow-x-auto">
        <div className="container mx-auto px-4 sm:px-6">
          <div className="flex justify-around 2xl:justify-start 2xl:space-x-1 2xl:min-w-0">
            {/* Account-Specific Pages */}
            <AppNavLink
              to="/"
              label="Dashboard"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <Activity className="w-4 h-4" />
                <span className="hidden 2xl:inline">Dashboard</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/bots"
              label="Bots"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/bots'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <Bot className="w-4 h-4" />
                <span className="hidden 2xl:inline">Bots</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/positions"
              label="Positions"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/positions'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <TrendingUp className="w-4 h-4" />
                <span className="hidden 2xl:inline">Positions</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/history"
              label="History"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base relative ${
                location.pathname === '/history'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <History className="w-4 h-4" />
                <span className="hidden 2xl:inline">History</span>
                {newHistoryItemsCount > 0 && (
                  <span className="absolute -top-1 -right-1 2xl:relative 2xl:top-0 2xl:right-0 bg-red-500 text-white text-xs font-bold rounded-full w-5 h-5 flex items-center justify-center">
                    {newHistoryItemsCount > 9 ? '9+' : newHistoryItemsCount}
                  </span>
                )}
              </div>
            </AppNavLink>
            <AppNavLink
              to="/portfolio"
              label="Portfolio"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/portfolio'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <Wallet className="w-4 h-4" />
                <span className="hidden 2xl:inline">Portfolio</span>
              </div>
            </AppNavLink>

            {/* Separator */}
            <div className="hidden 2xl:flex items-center px-1">
              <div className="h-6 w-px bg-slate-600" />
            </div>

            {/* General Pages */}
            <AppNavLink
              to="/news"
              label="News"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/news'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <Newspaper className="w-4 h-4" />
                <span className="hidden 2xl:inline">News</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/charts"
              label="Charts"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/charts'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <BarChart3 className="w-4 h-4" />
                <span className="hidden 2xl:inline">Charts</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/reports"
              label="Reports"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/reports'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <FileText className="w-4 h-4" />
                <span className="hidden 2xl:inline">Reports</span>
              </div>
            </AppNavLink>
            <AppNavLink
              to="/perps-backtest"
              label="Backtest"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/perps-backtest'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <FlaskConical className="w-4 h-4" />
                <span className="hidden 2xl:inline">Backtest</span>
              </div>
            </AppNavLink>

            {/* Separator */}
            <div className="hidden 2xl:flex items-center px-1">
              <div className="h-6 w-px bg-slate-600" />
            </div>

            {!singleUserMode && (
              <>
                <AppNavLink
                  to="/games"
                  label="Games"
                  className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                    location.pathname.startsWith('/games')
                      ? 'text-blue-400 border-b-2 border-blue-400'
                      : 'text-slate-400 hover:text-white'
                  }`}
                >
                  <div className="flex items-center space-x-1">
                    <Gamepad2 className="w-4 h-4" />
                    <span className="hidden 2xl:inline">Games</span>
                  </div>
                </AppNavLink>
                <AppNavLink
                  to="/chat"
                  label="Chat"
                  className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                    location.pathname === '/chat'
                      ? 'text-blue-400 border-b-2 border-blue-400'
                      : 'text-slate-400 hover:text-white'
                  }`}
                >
                  <div className="flex items-center space-x-1 relative">
                    <MessageSquare className="w-4 h-4" />
                    <span className="hidden 2xl:inline">Chat</span>
                    {totalChatUnread > 0 && (
                      <span className="absolute -top-1.5 -right-2 bg-blue-500 text-white text-[9px] font-bold min-w-[16px] h-4 flex items-center justify-center rounded-full px-1">
                        {totalChatUnread > 99 ? '99+' : totalChatUnread}
                      </span>
                    )}
                  </div>
                </AppNavLink>
                <AppNavLink
                  to="/social"
                  label="Social"
                  className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                    location.pathname === '/social'
                      ? 'text-blue-400 border-b-2 border-blue-400'
                      : 'text-slate-400 hover:text-white'
                  }`}
                >
                  <div className="flex items-center space-x-1">
                    <Users className="w-4 h-4" />
                    <span className="hidden 2xl:inline">Social</span>
                  </div>
                </AppNavLink>
              </>
            )}

            {/* Separator */}
            <div className="hidden 2xl:flex items-center px-1">
              <div className="h-6 w-px bg-slate-600" />
            </div>

            <AppNavLink
              to="/settings"
              label="Settings"
              className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                location.pathname === '/settings'
                  ? 'text-blue-400 border-b-2 border-blue-400'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              <div className="flex items-center space-x-1">
                <SettingsIcon className="w-4 h-4" />
                <span className="hidden 2xl:inline">Settings</span>
              </div>
            </AppNavLink>
            {isAdmin && (
              <AppNavLink
                to="/admin"
                label="Admin"
                className={`px-0 2xl:px-3 py-3 font-medium transition-colors text-sm 2xl:text-base ${
                  location.pathname === '/admin'
                    ? 'text-yellow-400 border-b-2 border-yellow-400'
                    : 'text-slate-400 hover:text-yellow-300'
                }`}
              >
                <div className="flex items-center space-x-1">
                  <Shield className="w-4 h-4" />
                  <span className="hidden 2xl:inline">Admin</span>
                </div>
              </AppNavLink>
            )}
          </div>
        </div>
      </nav>
      </header>

      {/* Main Content */}
      <main className="container mx-auto px-4 sm:px-6 py-4 sm:py-8">
        <Suspense fallback={
          <div className="flex items-center justify-center min-h-[400px]">
            <LoadingSpinner size="lg" text="Loading..." />
          </div>
        }>
          <Routes>
            <Route path="/" element={<Dashboard onNavigate={() => {}} />} />
            <Route path="/bots" element={<Bots />} />
            <Route path="/positions" element={<Positions />} />
            <Route path="/history" element={<ClosedPositions />} />
            <Route path="/portfolio" element={<Portfolio />} />
            <Route path="/news" element={<News />} />
            <Route path="/charts" element={<Charts />} />
            <Route path="/perps-backtest" element={<PerpsBacktest />} />
            <Route path="/reports" element={<Reports />} />
            <Route path="/settings" element={<Settings />} />
            {!singleUserMode && (
              <>
                <Route path="/games/*" element={<Games />} />
                <Route path="/social" element={<Social />} />
                <Route path="/chat" element={<Chat />} />
              </>
            )}
            <Route path="/admin" element={<Admin />} />
            {/* Redirect unknown routes to dashboard */}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </main>

      {/* Footer */}
      <footer className="bg-slate-800 border-t border-slate-700 py-4 mt-8">
        <div className="container mx-auto px-4 sm:px-6 text-center">
          <p className="text-sm text-slate-400">
            &copy; {new Date().getFullYear()} Romero Tech Solutions. All rights reserved.
          </p>
          <p className="text-xs text-slate-600 mt-1">
            <span className="text-slate-500">Zenith Grid</span> is a Romero Tech Solutions product
          </p>
        </div>
      </footer>

      {/* Add Account Modal */}
      <AddAccountModal
        isOpen={showAddAccountModal}
        onClose={() => setShowAddAccountModal(false)}
      />

      {/* About Modal */}
      <AboutModal
        isOpen={showAboutModal}
        onClose={() => setShowAboutModal(false)}
      />

      {/* Donation Modal */}
      <DonationModal
        isOpen={showDonationModal}
        onClose={() => setShowDonationModal(false)}
      />

      {/* Logout Confirmation Modal */}
      {showLogoutConfirm && (
        <div className="fixed inset-0 modal-viewport bg-black/70 flex items-center justify-center z-50 p-4">
          <div className="w-full max-w-sm bg-slate-800 rounded-lg shadow-2xl border border-slate-700">
            {/* Modal Header */}
            <div className="flex items-center justify-between p-4 border-b border-slate-700">
              <div className="flex items-center space-x-2">
                <AlertTriangle className="w-5 h-5 text-yellow-400" />
                <h3 className="text-lg font-semibold text-white">Confirm Sign Out</h3>
              </div>
              <button
                onClick={() => setShowLogoutConfirm(false)}
                className="text-slate-400 hover:text-white transition-colors"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Modal Body */}
            <div className="p-4">
              <p className="text-slate-300 text-sm">
                Are you sure you want to sign out? You will need to log in again to access your account.
              </p>
            </div>

            {/* Modal Footer */}
            <div className="flex justify-end space-x-3 p-4 border-t border-slate-700">
              <button
                onClick={() => setShowLogoutConfirm(false)}
                className="px-4 py-2 text-slate-300 hover:text-white hover:bg-slate-700 rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                onClick={() => {
                  setShowLogoutConfirm(false)
                  logout()
                }}
                className="px-4 py-2 bg-red-600 hover:bg-red-700 text-white font-medium rounded-lg transition-colors"
              >
                Sign Out
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Persistent Mini Video Player */}
      <MiniPlayer />

      {/* Persistent Article Reader Mini Player */}
      <ArticleReaderMiniPlayer />
    </div>
    </ArticleReaderProvider>
    </VideoPlayerProvider>
    </ConfirmProvider>
    </NotificationProvider>
  )
}

// Verify Email route handler (works regardless of auth state)
function VerifyEmailRoute() {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const token = searchParams.get('token') || ''

  if (!token) {
    return <Navigate to="/" replace />
  }

  return (
    <VerifyEmail
      token={token}
      onComplete={() => navigate('/', { replace: true })}
    />
  )
}

// MFA Email Verify route handler (works regardless of auth state)
function MFAEmailVerifyRoute() {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const token = searchParams.get('token') || ''

  if (!token) {
    return <Navigate to="/" replace />
  }

  return (
    <MFAEmailVerify
      token={token}
      onComplete={() => navigate('/', { replace: true })}
    />
  )
}

// Reset Password route handler (works regardless of auth state)
function ResetPasswordRoute() {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const token = searchParams.get('token') || ''

  if (!token) {
    return <Navigate to="/" replace />
  }

  return (
    <ResetPassword
      token={token}
      onComplete={() => navigate('/', { replace: true })}
    />
  )
}

// Root App component - handles authentication wrapper
function App() {
  const { isAuthenticated, isLoading, user, acceptTerms, logout, showSessionLimitsPopup, sessionPolicy, sessionExpiryCountdown, acknowledgeSessionLimits } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [isAcceptingTerms, setIsAcceptingTerms] = useState(false)
  const [mfaDismissed, setMfaDismissed] = useState(
    () => localStorage.getItem(MFA_DISMISSED_KEY) === 'true'
  )
  // RBAC: check settings:write for MFA encouragement gate (can't use usePermission hook due to early returns)
  const canWriteSettings = user?.is_superuser || user?.permissions?.includes('settings:write')

  // Handle special routes that work regardless of auth state
  if (location.pathname === '/verify-email') {
    return <VerifyEmailRoute />
  }
  if (location.pathname === '/reset-password') {
    return <ResetPasswordRoute />
  }
  if (location.pathname === '/accept-invite') {
    return <AcceptInvite />
  }
  if (location.pathname === '/mfa-email-verify') {
    return <MFAEmailVerifyRoute />
  }

  // Handle demo login shortcuts
  const demoMatch = location.pathname.match(
    /^\/(demo_(?:usd|btc|both))$/
  )
  if (demoMatch) {
    return <DemoLogin username={demoMatch[1]} />
  }

  // Handle terms acceptance
  const handleAcceptTerms = async () => {
    setIsAcceptingTerms(true)
    try {
      await acceptTerms()
    } catch (error) {
      console.error('Failed to accept terms:', error)
    } finally {
      setIsAcceptingTerms(false)
    }
  }

  // Handle terms decline - log the user out
  const handleDeclineTerms = () => {
    logout()
  }

  // Show loading spinner while checking auth state
  if (isLoading) {
    return (
      <div className="min-h-screen bg-slate-900 flex items-center justify-center">
        <LoadingSpinner size="lg" text="Loading..." />
      </div>
    )
  }

  // Show login page if not authenticated
  if (!isAuthenticated) {
    return <Login />
  }

  // Gate: Email verification required
  if (user && !user.email_verified) {
    return <EmailVerificationPending />
  }

  // Show risk disclaimer if user hasn't accepted terms yet
  if (user && !user.terms_accepted_at) {
    return (
      <RiskDisclaimer
        onAccept={handleAcceptTerms}
        onDecline={handleDeclineTerms}
        isLoading={isAcceptingTerms}
      />
    )
  }

  // Gate: MFA encouragement (one time, after email verified + terms accepted)
  if (user && canWriteSettings && !user.mfa_enabled && !user.mfa_email_enabled && !mfaDismissed) {
    return (
      <MFAEncouragement
        onSetupMFA={() => {
          setMfaDismissed(true)
          navigate('/settings')
        }}
        onSkip={() => setMfaDismissed(true)}
      />
    )
  }

  // Gate: Session limits notice
  if (user && showSessionLimitsPopup && sessionPolicy) {
    return (
      <SessionLimitsNotice
        policy={sessionPolicy}
        onAcknowledge={acknowledgeSessionLimits}
      />
    )
  }

  // Show main app content (AccountProvider here ensures accounts fetch only after auth)
  return (
    <AccountProvider>
      {sessionExpiryCountdown !== null && sessionExpiryCountdown > 0 && (
        <div className="fixed top-0 left-0 right-0 safe-top-banner z-[200] bg-red-600/95 text-white text-center py-2 px-4 text-sm font-medium backdrop-blur-sm">
          Session expires in {sessionExpiryCountdown}s — you will be logged out automatically
        </div>
      )}
      <AppContent />
    </AccountProvider>
  )
}

// Bridges the active account's paper status into NotificationContext so it can
// suppress paper notifications while a real account is selected. Uses optional
// (non-throwing) context accessors so that if this is ever mounted in the wrong
// place in the provider tree, the feature degrades silently instead of crashing
// the whole app to a blank screen (regression guard for the v3.0.0 white-screen).
export function PaperNotificationBridge() {
  const account = useAccountOptional()
  const notifications = useNotificationsOptional()
  const selectedAccount = account?.selectedAccount ?? null
  const setActiveAccountIsPaper = notifications?.setActiveAccountIsPaper
  useEffect(() => {
    if (!setActiveAccountIsPaper) return
    setActiveAccountIsPaper(
      selectedAccount ? !!selectedAccount.is_paper_trading : null
    )
  }, [selectedAccount, setActiveAccountIsPaper])
  return null
}

// Export with AuthProvider wrapper. Cookie consent sits outside the auth
// gates so first-time visitors are asked before any non-essential cookie
// can be set — including on the login and terms screens.
function AppWithAuth() {
  return (
    <BrandProvider>
      <SystemConfigProvider>
        <ThemeProvider>
          <AuthProvider>
            <CookieConsentProvider>
              <App />
              <CookieConsentBanner />
            </CookieConsentProvider>
          </AuthProvider>
        </ThemeProvider>
      </SystemConfigProvider>
    </BrandProvider>
  )
}

export default AppWithAuth
