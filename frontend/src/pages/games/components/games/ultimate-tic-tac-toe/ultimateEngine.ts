/**
 * Ultimate Tic-Tac-Toe engine — canonical implementation lives in the
 * `shared-games` package. This module is a thin re-export shim so existing
 * imports keep working; add new logic upstream, never here.
 *
 * Seam note: the random-fallback AI move takes an optional threaded RNG
 * (defaults to live randomness, preserving existing call sites).
 */
export * from 'shared-games/engines/ultimate-tic-tac-toe'
