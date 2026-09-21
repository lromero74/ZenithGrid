/**
 * Canasta base engine — canonical implementation lives in the
 * `shared-games` package. This module is a thin re-export shim so existing
 * imports keep working; add new logic upstream, never here.
 *
 * Seam note: game creation takes an optional threaded RNG (defaults to
 * live randomness, preserving existing call sites).
 * The VS engine (`CanastaVsEngine`) already reuses the base meld/scoring
 * helpers and is a later full room-merge candidate — see the SharedGames
 * plan.
 */
export * from 'shared-games/engines/canasta'
