/**
 * Mahjong engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Seam notes: layouts and tile art stay host-side — `createGame` takes the
 * layout plus tile definitions, and shuffles take an optional threaded RNG
 * (defaults to live randomness, preserving existing call sites).
 */
export * from 'shared-games/engines/mahjong'
