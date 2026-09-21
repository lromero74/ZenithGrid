/**
 * Blackjack VS engine — merged upstream into the `shared-games`
 * package (`engines/blackjack/multiplayer.ts`). This module is a thin
 * re-export shim so existing imports keep working; add new logic
 * upstream, never here.
 *
 * Behavior is identical to the original embedded engine (proven by the
 * differential parity test in shared-games `parity/`), plus an optional
 * threaded RNG on `createVsGame`/`vsDeal` (defaults preserve call sites).
 */
export * from 'shared-games/engines/blackjack'
