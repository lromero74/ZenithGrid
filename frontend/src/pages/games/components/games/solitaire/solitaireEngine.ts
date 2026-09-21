/**
 * Solitaire engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Note: the old local module also re-exported card helpers/types from the
 * games card utils; those now come from `shared-games` through this same
 * barrel (canonical card helpers live in `shared-games/utils`).
 */
export * from 'shared-games/engines/solitaire'
