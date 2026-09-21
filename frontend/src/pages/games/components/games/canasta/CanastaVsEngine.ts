/**
 * Canasta VS engine — merged upstream into the `shared-games` package
 * (`engines/canasta/multiplayer.ts`). This module is a thin re-export
 * shim so existing imports keep working; add new logic upstream, never
 * here.
 *
 * Behavior is identical to the original embedded engine (proven by the
 * differential parity test in shared-games `parity/`), plus an optional
 * threaded RNG on `createVsCanastaGame` (defaults preserve call sites).
 * Team-independent meld/scoring/sorting helpers now have a single
 * implementation in the base engine — the two modes cannot drift on
 * rules.
 */
export * from 'shared-games/engines/canasta'
