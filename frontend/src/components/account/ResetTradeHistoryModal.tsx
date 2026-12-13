/**
 * Reset Trade History Modal
 *
 * Confirmation dialog for flushing all trade history (positions, trades,
 * signals, order history, AI opinion logs, account value snapshots) for
 * a single account. Bots, blacklisted coins, and account settings are
 * preserved.
 *
 * Pattern follows PanicSellModal: configure → confirm (type RESET) →
 * MFA → result.
 */

import { useState, useEffect, useRef } from 'react'
import { accountApi, positionsApi } from '../../services/api'
import { getApiErrorMessage } from '../../utils/apiError'

type Step = 'confirm' | 'mfa' | 'done'
type MfaMethod = 'totp' | 'email' | 'none'

interface ResetTradeHistoryModalProps {
  isOpen: boolean
  onClose: () => void
  accountId: number
  accountName: string
  onSuccess?: () => void
}

export function ResetTradeHistoryModal({
  isOpen,
  onClose,
  accountId,
  accountName,
  onSuccess,
}: ResetTradeHistoryModalProps) {
  const [step, setStep] = useState<Step>('confirm')
  const [confirmText, setConfirmText] = useState('')
  const [mfaCode, setMfaCode] = useState('')
  const [mfaMethod, setMfaMethod] = useState<MfaMethod | null>(null)
  const [mfaMaskedEmail, setMfaMaskedEmail] = useState<string | null>(null)
  const [mfaSending, setMfaSending] = useState(false)
  const [mfaSent, setMfaSent] = useState(false)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [result, setResult] = useState<{
    message: string
    deleted: Record<string, number>
    bots_preserved: number
  } | null>(null)
  const confirmInputRef = useRef<HTMLInputElement>(null)
  const mfaInputRef = useRef<HTMLInputElement>(null)

  // Focus inputs when step changes
  useEffect(() => {
    if (step === 'confirm') setTimeout(() => confirmInputRef.current?.focus(), 100)
    if (step === 'mfa') setTimeout(() => mfaInputRef.current?.focus(), 100)
  }, [step])

  if (!isOpen) return null

  const handleGoToMfa = async () => {
    setMfaSending(true)
    setSubmitError(null)
    try {
      const mfaResult = await positionsApi.panicSellSendMfa()
      setMfaMethod(mfaResult.method)
      setMfaMaskedEmail(mfaResult.masked_email || null)
      if (mfaResult.method === 'email') setMfaSent(true)
      if (mfaResult.method === 'none') {
        // No MFA configured — submit directly
        await _doSubmit(undefined)
        return
      }
      setStep('mfa')
    } catch (err: unknown) {
      setSubmitError(getApiErrorMessage(err, 'Unknown error', { includeErrorMessage: true }))
    } finally {
      setMfaSending(false)
    }
  }

  const handleResendMfa = async () => {
    setMfaSending(true)
    try {
      await positionsApi.panicSellSendMfa()
      setMfaSent(true)
      setMfaCode('')
    } finally {
      setMfaSending(false)
    }
  }

  const _doSubmit = async (code: string | undefined) => {
    setIsSubmitting(true)
    setSubmitError(null)
    try {
      const res = await accountApi.resetTradeHistory(accountId, code)
      setResult(res)
      setStep('done')
      if (onSuccess) onSuccess()
    } catch (err: unknown) {
      setSubmitError(getApiErrorMessage(err, 'Unknown error', { includeErrorMessage: true }))
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleMfaSubmit = () => _doSubmit(mfaCode)

  const handleClose = () => {
    setStep('confirm')
    setConfirmText('')
    setMfaCode('')
    setMfaMethod(null)
    setMfaMaskedEmail(null)
    setMfaSent(false)
    setSubmitError(null)
    setResult(null)
    onClose()
  }

  return (
    <div className="fixed inset-0 modal-viewport bg-black/60 z-50 flex items-center justify-center p-4" data-testid="reset-trade-history-modal">
      <div className="bg-slate-800 border border-slate-700 rounded-xl w-full max-w-md max-h-[95vh] flex flex-col shadow-2xl">

        {/* Header — pinned above the scroll region so the close button stays
            reachable on a short (landscape) phone viewport */}
        <div className="flex items-center justify-between p-6 border-b border-slate-700 shrink-0">
          <div className="flex items-center gap-2">
            <span className="text-2xl">🔄</span>
            <h2 className="text-lg font-bold text-white">Reset Trade History</h2>
          </div>
          {step !== 'done' && (
            <button onClick={handleClose} className="text-slate-400 hover:text-white transition-colors text-xl leading-none">
              ✕
            </button>
          )}
        </div>

        {/* Body — the scroll region. Each step's own action buttons live at the end
            of its content, so they scroll into view with it. */}
        <div className="p-6 overflow-y-auto flex-1 min-h-0">

          {/* ── Step 1: Confirm ──────────────────────────────────────────── */}
          {step === 'confirm' && (
            <div className="space-y-5">
              <div className="bg-red-500/10 border border-red-500/30 rounded-lg p-4 text-sm space-y-2">
                <p className="text-red-300 font-semibold">Warning</p>
                <p className="text-slate-300">
                  This will permanently delete <strong>ALL</strong> trade history,
                  positions, and account value tracking for{' '}
                  <strong className="text-white">{accountName}</strong>.
                </p>
                <p className="text-slate-300">
                  Your bots and settings will be preserved (bots will be stopped and
                  reservations cleared), but all historical data (trades, signals,
                  P&amp;L, account value charts) will be reset as if you just deposited
                  fresh funds.
                </p>
                <p className="text-slate-300">
                  Resting bot limit/post-only orders on the exchange are cancelled
                  first. This does <strong>not</strong> sell your holdings — liquidate
                  first if you want a flat wallet.
                </p>
                <p className="text-red-400 font-semibold">
                  This action CANNOT be undone.
                </p>
              </div>

              <div>
                <label className="block text-sm text-slate-300 mb-2">
                  Type <span className="font-mono font-bold text-red-400">RESET</span> to proceed
                </label>
                <input
                  ref={confirmInputRef}
                  type="text"
                  value={confirmText}
                  onChange={(e) => setConfirmText(e.target.value)}
                  placeholder="RESET"
                  className="w-full bg-slate-700 border border-slate-600 text-white px-3 py-2 rounded-lg text-sm focus:outline-none focus:border-red-500"
                />
              </div>

              {submitError && (
                <p className="text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-lg p-3">
                  {submitError}
                </p>
              )}

              <div className="flex gap-3">
                <button
                  onClick={handleClose}
                  className="flex-1 bg-slate-700 hover:bg-slate-600 text-slate-300 py-2.5 rounded-lg font-semibold transition-colors"
                >
                  Cancel
                </button>
                <button
                  onClick={handleGoToMfa}
                  disabled={confirmText !== 'RESET' || mfaSending}
                  className="flex-1 bg-red-600 hover:bg-red-700 text-white py-2.5 rounded-lg font-semibold transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  {mfaSending ? 'Verifying...' : 'Next →'}
                </button>
              </div>
            </div>
          )}

          {/* ── Step 2: MFA ──────────────────────────────────────────────── */}
          {step === 'mfa' && (
            <div className="space-y-5">
              <div className="text-center space-y-1">
                <p className="text-2xl">🔐</p>
                <p className="text-white font-semibold">MFA Verification</p>
                {mfaMethod === 'totp' && (
                  <p className="text-sm text-slate-400">Enter the code from your authenticator app</p>
                )}
                {mfaMethod === 'email' && (
                  <p className="text-sm text-slate-400">
                    {mfaSent
                      ? <>A 6-digit code was sent to <span className="text-white">{mfaMaskedEmail}</span></>
                      : 'Sending code...'}
                  </p>
                )}
              </div>

              <div>
                <input
                  ref={mfaInputRef}
                  type="text"
                  inputMode="numeric"
                  value={mfaCode}
                  onChange={(e) => setMfaCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  placeholder="000000"
                  className="w-full bg-slate-700 border border-slate-600 text-white px-3 py-3 rounded-lg text-center text-xl tracking-widest font-mono focus:outline-none focus:border-red-500"
                  onKeyDown={(e) => { if (e.key === 'Enter' && mfaCode.length === 6) handleMfaSubmit() }}
                />
              </div>

              {mfaMethod === 'email' && (
                <button
                  onClick={handleResendMfa}
                  disabled={mfaSending}
                  className="w-full text-sm text-slate-400 hover:text-slate-300 transition-colors disabled:opacity-50"
                >
                  {mfaSending ? 'Sending...' : 'Resend code'}
                </button>
              )}

              {submitError && (
                <p className="text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-lg p-3">
                  {submitError}
                </p>
              )}

              <div className="flex gap-3">
                <button
                  onClick={() => { setStep('confirm'); setSubmitError(null) }}
                  className="flex-1 bg-slate-700 hover:bg-slate-600 text-slate-300 py-2.5 rounded-lg font-semibold transition-colors"
                >
                  ← Back
                </button>
                <button
                  onClick={handleMfaSubmit}
                  disabled={mfaCode.length !== 6 || isSubmitting}
                  className="flex-1 bg-red-600 hover:bg-red-700 text-white py-2.5 rounded-lg font-semibold transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  {isSubmitting ? 'Resetting...' : '🔄 Reset History'}
                </button>
              </div>
            </div>
          )}

          {/* ── Step 3: Done ─────────────────────────────────────────────── */}
          {step === 'done' && result && (
            <div className="space-y-4">
              <div className="space-y-2 text-sm">
                <p className="text-green-400 font-semibold mb-3">✓ {result.message}</p>
                <p className="text-slate-300 font-medium mb-1">Deleted:</p>
                <ul className="text-slate-400 text-xs space-y-0.5 pl-4">
                  {Object.entries(result.deleted).map(([key, count]) => (
                    count > 0 ? (
                      <li key={key}>• {key.replace(/_/g, ' ')}: {count}</li>
                    ) : null
                  ))}
                </ul>
                {result.bots_preserved > 0 && (
                  <p className="text-slate-300 mt-2">
                    ✓ {result.bots_preserved} bot(s) preserved (stats reset)
                  </p>
                )}
              </div>

              <button
                onClick={handleClose}
                className="w-full bg-slate-700 hover:bg-slate-600 text-white py-2.5 rounded-lg font-semibold transition-colors mt-2"
              >
                Close
              </button>
            </div>
          )}

          {/* ── Error on done step ──────────────────────────────────────── */}
          {step === 'done' && !result && submitError && (
            <div className="space-y-4">
              <div className="bg-red-500/10 border border-red-500/30 rounded-lg p-4 text-sm text-red-300">
                <p className="font-semibold mb-1">Reset failed</p>
                <p>{submitError}</p>
              </div>
              <button
                onClick={handleClose}
                className="w-full bg-slate-700 hover:bg-slate-600 text-white py-2.5 rounded-lg font-semibold transition-colors"
              >
                Close
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}