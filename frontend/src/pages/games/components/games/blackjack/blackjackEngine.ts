/**
 * Blackjack engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Seam note: shoe/AI-bet randomness takes an optional threaded RNG
 * (defaults to live randomness, preserving existing call sites).
 * The separate VS engine (`blackjackVsEngine`) is a later merge
 * candidate — see the SharedGames plan.
 */
export * from 'shared-games/engines/blackjack'
