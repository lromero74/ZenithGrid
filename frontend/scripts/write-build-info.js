// Writes frontend/public/build-info.json at build time so the running app
// can display its own build tag at RUNTIME (fetched by AboutModal).
// Git state is baked into this JSON file, never into JS, to avoid Vite
// cache issues when git tags change (see vite.config.ts comment).
// All git lookups are best-effort with safe fallbacks; never throws.
import { execFileSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'public')

function git(args, fallback) {
  try {
    return execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim() || fallback
  } catch {
    return fallback
  }
}

function write(info) {
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'build-info.json'), `${JSON.stringify(info, null, 2)}\n`)
}

try {
  write({
    tag: git(['describe', '--tags', '--exact-match'], 'dev'),
    sha: git(['rev-parse', '--short', 'HEAD'], 'unknown'),
    date: new Date().toISOString(),
    dirty: git(['status', '--porcelain'], '') !== '',
  })
} catch {
  // Last-resort fallback: never fail the build over a stamp file.
  try {
    write({ tag: 'dev', sha: 'unknown', date: new Date().toISOString(), dirty: false })
  } catch {
    // ignore
  }
}
