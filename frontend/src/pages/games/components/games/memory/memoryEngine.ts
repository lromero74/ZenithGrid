/**
 * Memory engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Seam note: deck creation takes an optional threaded RNG (defaults to
 * live randomness); `createSeededDeck` is the explicit-rng alias the
 * multiplayer component already imports.
 */
export * from 'shared-games/engines/memory'
