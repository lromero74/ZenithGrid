/**
 * Bridge engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Seam note: deal/creation entry points (createBridgeGame, makeBid,
 * passBid, nextHand) take an optional threaded RNG (defaults to live
 * randomness, preserving existing call sites).
 */
export * from 'shared-games/engines/bridge'
