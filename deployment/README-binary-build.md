# Standalone binary build — proof of concept

First slice of `docs/PRPs/executable-licensing.md`: prove the backend can be
compiled into a single Nuitka executable at all, with no licensing yet. This
document records what was learned so the next slice (cross-platform CI,
licensing, code signing) doesn't have to rediscover it.

## What works

- **Nuitka 4.1.3** compiles the full backend — FastAPI, SQLAlchemy, pandas,
  numpy, web3, eth_account, coinbase-advanced-py, anthropic/google-generativeai/openai
  SDKs, APScheduler, trafilatura — into a working onefile binary, using just
  `--onefile --enable-plugin=numpy`. No dependency required special-casing
  beyond that.
- **Python 3.12**, not the ambient 3.14. Nuitka's Python 3.14 support is
  unverified; 3.12 (already available via Homebrew) worked cleanly. Use a
  dedicated venv (`deployment/.nuitka-build-venv/`, gitignored) so the build
  toolchain never touches the app's normal `backend/venv`.
- Output size: ~117MB compressed onefile binary (~550MB uncompressed before
  onefile compression), compiling ~4950 C files. On this machine (Apple
  Silicon, ccache-less first build) the full compile took roughly 15-20
  minutes; expect subsequent builds to be faster once `ccache` is installed
  (Nuitka warns it isn't in use and re-compiles identical code every time
  without it).

## Frozen-detection: `sys.frozen` is wrong, `__compiled__` is right

Nuitka does **not** set `sys.frozen = True` (that's a PyInstaller convention).
It injects a `__compiled__` name into the **globals of every module it
compiles**, not just `__main__` — confirmed empirically, including from an
imported (non-entry-point) module. `backend/app/utils/resource_paths.py`
checks `"__compiled__" in globals()` for this reason.

## Two different "frozen" root directories — this was a real bug

Nuitka onefile binaries have **two distinct locations**, and conflating them
was the one real bug found in this slice:

1. **`__compiled__.containing_dir`** — the directory containing the *stable*
   original binary file. Same across every launch. Use this for anything that
   must persist across restarts (caches: coin icons, news images, blacklists,
   debt-ceiling check state).
2. **The onefile runtime extraction dir** (`Path(sys.executable).parent`) — a
   fresh temp directory (`/private/var/folders/.../onefile_<pid>_<n>_<hash>/`)
   created on every process launch and gone once it exits. This is where
   `--include-data-dir`/`--include-data-file` bundled assets actually land at
   runtime — **not** `containing_dir`. Use this only for read-only assets
   shipped inside the binary (e.g. the built frontend).

Getting this backwards (pointing `get_frontend_dist_path()` at
`containing_dir` instead of the extraction dir) made the compiled binary
silently fall back to the dev-mode "open the frontend at localhost:5173" JSON
response instead of serving the embedded SPA — health checks still passed, so
this would have been easy to ship unnoticed without an explicit SPA-content
check in the build script's verification step.

## Build script gotchas

- `.env` is resolved by pydantic-settings relative to **CWD**, not the
  binary's location. The build script's verification step runs the binary
  from `backend/` (`cd backend && ../deployment/dist-binary/zenithgrid`) for
  this reason — running it from anywhere else needs its own config-discovery
  strategy (a later PRP phase: OS-native keyrings / a config directory next
  to the binary).
- **Always check port 8100 isn't already serving something before "verifying"
  the binary.** The first pass of this script had no such check, and its
  health/SPA checks silently passed against the *already-running dev backend*
  instead of the binary it had just built — a false positive that would have
  masked the `containing_dir` vs. extraction-dir bug above. The script now
  refuses to proceed if port 8100 answers before it launches anything.
- `--output-filename=zenithgrid` produces a binary named exactly `zenithgrid`
  (no `.bin` suffix) — Nuitka only appends `.bin` when you don't override the
  filename.

## Explicitly not done in this slice

License verification, hardware fingerprinting, the RTS-integrated license
server, GitHub Actions cross-platform matrix builds (Windows/Linux untested —
Nuitka requires building natively on each target OS), code signing /
notarization, the system tray helper, and SaaS↔local data migration. See
`docs/PRPs/executable-licensing.md` for the full scope.

## Running it yourself

```bash
bash deployment/build-binary.sh
```

Requires `python3.12` on PATH and Xcode Command Line Tools (or another C
toolchain) installed. Output: `deployment/dist-binary/zenithgrid`. The script
builds the frontend, compiles, and self-verifies (health check + SPA content
check) before reporting success.
