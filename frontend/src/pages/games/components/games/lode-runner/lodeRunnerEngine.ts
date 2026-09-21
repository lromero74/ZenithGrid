/**
 * Lode Runner engine — canonical implementation lives in the
 * `shared-games` package. This module is a thin re-export shim so existing
 * imports keep working; add new logic upstream, never here.
 *
 * Fully deterministic engine (no randomness) — no RNG seam needed.
 */
export * from 'shared-games/engines/lode-runner'
