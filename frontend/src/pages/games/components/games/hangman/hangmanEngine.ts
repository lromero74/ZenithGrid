/**
 * Hangman engine — canonical implementation lives in the `shared-games`
 * package. This module is a thin re-export shim so existing imports keep
 * working; add new logic upstream, never here.
 *
 * Seam notes: guessed letters cross as `string[]` (JSON-safe; the old
 * local engine took `Set`), `selectWord` takes the word list (host
 * content) plus a threaded RNG, and `isGameLost` takes the max explicitly.
 */
export * from 'shared-games/engines/hangman'
