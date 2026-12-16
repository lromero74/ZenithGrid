# Standalone binary build

Two slices of `docs/PRPs/executable-licensing.md`, both local macOS only,
no licensing yet. This document records what was learned so later slices
(cross-platform CI, licensing, code signing) don't have to rediscover it.

- **Slice 1**: prove the backend + embedded frontend compile into a working
  Nuitka executable at all. Shipped v3.21.0.
- **Slice 2**: make it actually installable end-to-end (Redis, database,
  `.env` secrets, an admin user) by adapting the existing GUI installer
  (`setup.py --gui` / `installer/web_server.py`) to work against a compiled
  binary distribution instead of a git-clone checkout, and compiling the
  installer itself into a second binary (`zenithgrid-installer`).

## What works

- **Nuitka 4.1.3** compiles the full backend — FastAPI, SQLAlchemy, pandas,
  numpy, web3, eth_account, coinbase-advanced-py, anthropic/google-generativeai/openai
  SDKs, APScheduler, trafilatura — cleanly, using just `--enable-plugin=numpy`.
  No dependency required special-casing beyond that.
- **Python 3.12**, not the ambient 3.14. Nuitka's Python 3.14 support is
  unverified; 3.12 (already available via Homebrew) worked cleanly. Use a
  dedicated venv (`deployment/.nuitka-build-venv/`, gitignored) so the build
  toolchain never touches the app's normal `backend/venv`.
- `installer/web_server.py` (stdlib-only) also compiles cleanly and is much
  faster (~7MB, seconds not minutes) since it has none of the app's heavy
  dependencies.
- Reusing the *existing* GUI installer instead of building new
  Redis-bundling/setup-wizard infrastructure: `setup.py`'s
  `ensure_redis_available()` (installs Redis via Homebrew, starts it) works
  completely unchanged for a binary distribution. Deliberately **not**
  bundling a `redis-server` binary — see the PRP's "Design Decision" section
  for why.

## `--standalone`, not `--onefile` — the zenithgrid app binary specifically

Slice 1 shipped with `--onefile` (a single compressed executable) and it
worked fine for normal serving. Slice 2 added one-shot CLI bootstrap modes
(`zenithgrid --init-db`, `zenithgrid --create-admin ...`) that the installer
needs to call — and under `--onefile`, **these silently never ran**: the
compiled binary always fell through to normal serve mode regardless of the
flags passed, as if `sys.argv` were empty.

This was hard to isolate — smaller reproductions (a trivial script, a
FastAPI+uvicorn app, even the exact same heavy dependency set as standalone
imports, all under `--onefile`) all correctly received extra CLI args.
The bug only showed up in the real ~5000-file compile of the actual
`app/main.py`. The root cause (something about onefile's bootstrap→payload
re-exec process specifically for this dependency graph) was never fully
isolated, but the fix was conclusive: compiling with `--standalone` instead
(confirmed via the same binary code, same flags otherwise) correctly
receives argv and runs `--init-db`/`--create-admin` as expected.

**Consequence**: `zenithgrid` is now a *directory*
(`deployment/dist-binary/zenithgrid/`, containing the `zenithgrid`
executable plus its `.so` dependencies and data files), not a single
portable file. `zenithgrid-installer` stays `--onefile` (stdlib-only,
unaffected by this bug, and a single file is nicer for something users
download and double-click first). `build-binary.sh` normalizes Nuitka's
default `main.dist/` naming to a clean `zenithgrid/zenithgrid` layout so
the installer's binary-detection convention doesn't need to know Nuitka's
internal naming.

If a future slice wants a true single-file `zenithgrid` binary again (e.g.
for a nicer download experience), this needs its own investigation —
possibly filing a Nuitka issue with a minimal repro built from the real
`app/main.py`, not another isolated guess.

## Frozen-detection: `sys.frozen` is wrong, `__compiled__` is right

Nuitka does **not** set `sys.frozen = True` (that's a PyInstaller convention).
It injects a `__compiled__` name into the **globals of every module it
compiles**, not just `__main__` — confirmed empirically, including from an
imported (non-entry-point) module. `backend/app/utils/resource_paths.py`
(app binary) and `installer/web_server.py` (installer binary) both check
`"__compiled__" in globals()` for this reason. Each binary implements its
own copy since they're compiled and distributed completely separately —
not worth sharing a module across them for two small helpers.

## Two different "frozen" root directories — a real bug, found twice

Nuitka binaries have **two distinct locations**, and conflating them was a
real bug found independently in *both* binaries:

1. **`__compiled__.containing_dir`** — the directory containing the *stable*
   original binary file (or, for `--standalone`, the dist directory). Same
   across every launch. Use this for anything that must persist across
   restarts: caches (coin icons, news images, blacklists, debt-ceiling check
   state) in the app binary; the sibling `zenithgrid` binary lookup and
   `.env`/`trading.db` paths in the installer.
2. **The onefile runtime extraction dir** (`Path(sys.executable).parent`) — a
   fresh temp directory (`/private/var/folders/.../onefile_<pid>_<n>_<hash>/`)
   created on every process launch and gone once it exits. **Only relevant to
   `--onefile` builds** (the app binary is `--standalone` now, so this only
   applies to the installer). This is where `--include-data-dir`/
   `--include-data-file` bundled assets actually land at runtime — **not**
   `containing_dir`. Use this only for read-only assets shipped inside the
   binary.

Two independent instances of getting this backwards, both caught by tests
before shipping, not by manual inspection:

- App binary: `get_frontend_dist_path()` pointed at `containing_dir` instead
  of the extraction dir, so the compiled binary silently fell back to the
  dev-mode "open the frontend at localhost:5173" JSON response instead of
  serving the embedded SPA. Health checks still passed — only caught because
  the build script's verification step checks actual SPA *content*, not just
  HTTP status.
- Installer binary: `INSTALLER_DIR` (used to find bundled `index.html`)
  used a bare `Path(__file__).resolve().parent`, not frozen-aware at all.
  Caught by `TestInstallerDataDir` before ever compiling — write the test
  for "does X resolve correctly when frozen" for every new bundled-asset
  lookup, don't wait to discover it by running the binary.
- Installer binary, second instance: `PROJECT_ROOT` itself (used for
  `.env`/`trading.db` paths, `sys.path.insert` for `import setup`, and
  everything else) had the *identical* bare `Path(__file__).resolve()`
  bug, one level up from `INSTALLER_DIR`. This one *wasn't* caught by a
  test first — it was caught by actually running the compiled installer
  against a fresh distribution directory and asking "does `/api/state`'s
  `env_exists`/`db_exists` report correctly," then proving it definitively
  by dropping a marker file where the fix predicted it should look.
  Lesson: for any "frozen root directory" constant, test it directly (as a
  function, not a load-time constant) — don't rely on downstream behavior
  to reveal it indirectly.

## Build script gotchas

- **`.env`/database paths are resolved relative to CWD**, not the binary's
  location — pydantic-settings' `env_file=".env"` for the app, and the
  installer's own `PROJECT_ROOT`-relative writes. The app binary must be run
  from a `backend/` subdirectory next to it; `_run_zenithgrid_cli()` in the
  installer always sets `cwd=PROJECT_ROOT/backend` for exactly this reason.
- **Always check port 8100 isn't already serving something before
  "verifying" a build.** Without this, health/SPA checks can silently pass
  against an *already-running dev backend* instead of the binary just built
  — a false positive that masked the frontend-serving bug above. Both build
  scripts refuse to proceed if port 8100 answers before they launch anything.
- **stdout is block-buffered once redirected to a file/pipe**, not
  line-buffered like a TTY. `build-installer-binary.sh`'s verification step
  greps the installer's stdout for its wizard URL — without
  `PYTHONUNBUFFERED=1`, the log stayed empty for 10+ seconds despite the
  server being up and answering requests correctly, because the print
  hadn't flushed yet. `build-binary.sh` doesn't have this problem since it
  polls via HTTP instead of grepping log output.
- **`set -e` + `pipefail` + a `grep | head` in a retry loop is a trap.**
  `URL=$(grep ... | head -1)` with no match yet (the expected case on early
  polling iterations) makes the whole pipeline exit non-zero, which
  immediately aborts the script under `pipefail` instead of retrying. Add
  `|| true` to any such assignment inside a polling loop.
- `--output-filename=X` behavior differs by mode: onefile names the
  executable exactly `X` (no suffix); a pure `--standalone`-only build also
  names it exactly `X` (also no suffix) — but onefile's own *intermediate*
  standalone stage (visible if a build gets interrupted mid-pipeline) names
  it `X.bin`. Don't assume the suffix without checking which final mode
  you're actually shipping.
- A `zenithgrid --create-admin` re-run against an already-registered email
  must not hard-fail (the installer wizard could plausibly be re-run after a
  crash) — `admin_bootstrap.create_admin_user(..., if_exists="return_existing")`
  marks the existing user email-verified and returns them instead of raising,
  shared by both the CLI path and setup.py's git-clone-install wrapper (one
  implementation, not two copies of the same idempotent-rerun logic).

## Startup-service installation (launchd/systemd) — binary mode

`/api/install-services` now generates and installs a service for the binary
distribution itself instead of reporting "not yet supported": one process
(the `zenithgrid` executable) serves both API and embedded frontend, so
there's a single plist/unit pointing straight at the binary — no venv,
uvicorn, or npm references at all, unlike the git-clone install's separate
backend/frontend services.

- **macOS**: `setup.create_launchd_plist_binary()` writes
  `deployment/com.zenithgrid.backend.plist` (`ProgramArguments` = the
  binary path directly), then `install_launchd_services_binary()` copies it
  to `~/Library/LaunchAgents/` and `launchctl load`s it — matches the
  git-clone macOS path, which also installs+loads directly since per-user
  LaunchAgents don't need `sudo`.
- **Linux**: `setup.create_systemd_service_binary()` writes
  `deployment/zenithgrid-app.service` (`ExecStart` = the binary path), but
  — matching the git-clone Linux path's existing behavior — does **not**
  auto-install it, since `/etc/systemd/system/` needs `sudo` and the
  installer shouldn't run unattended `sudo` commands. The response message
  gives the exact `sudo cp .../ && systemctl enable --now` commands to run
  manually.
- Both variants check port 8100 only (not 8100+5173 like the git-clone
  path's `ensure_runtime_ports_available()`) — binary mode has no separate
  frontend dev server.

## Explicitly not done yet

License verification, hardware fingerprinting, the RTS-integrated license
server, code signing / notarization, the system tray helper, SaaS↔local data
migration, OS-native credential storage.

## Tagged releases (CI-built installers)

Pushing a tag named `installer-v*` triggers `.github/workflows/build-installers.yml`:
Nuitka compiles the app binary and the installer binary natively on macOS,
Windows, and Ubuntu runners, self-verifies each, and attaches per-OS artifacts
(`zenithgrid-installer-<os>-<arch>[.exe]`, `zenithgrid-app-<os>-<arch>.zip`) to
the GitHub release. Windows and Linux builds exercise the previously untested
native-compile path — green CI on all three legs is the proof. `workflow_dispatch`
with `dry_run=true` proves the matrix without cutting a release.

## Windows build verification

The Windows build runs one C compiler job at a time to limit peak memory.
The verifier starts the executable directly and checks local HTTP responses
within one deadline. It reports startup failures and stops only the process
it started. Fresh Nuitka onefile executables are routinely terminated by
Windows Defender real-time protection a second or two after launch, which
looks exactly like a crashed verify step, so the workflow excludes the
workspace from Defender on Windows runners (they run as admin) via
`Add-MpPreference -ExclusionPath`. End-user machines have no such exclusion:
the first launch of an unsigned build will trigger SmartScreen and possibly
a Defender quarantine prompt, so publish the right-click, Run anyway / allow
flow alongside any release.

## Verifying end-to-end

Both scripts self-verify (compile → launch → real HTTP checks, not just
"did the process start"). Beyond that, two full fresh-environment
end-to-end runs (a genuinely empty directory, no `.env`, no `trading.db`)
confirmed the whole chain works:

- **Via the installer's own API directly**: installer detects
  `binary_mode` → `/api/configure` creates `.env` + initializes the schema
  (73 tables) via `zenithgrid --init-db` → `/api/admin` creates a real
  bcrypt-hashed superuser via `zenithgrid --create-admin` → `/api/finish`
  reports the right URL → the `zenithgrid` binary starts clean from that
  fresh `backend/` directory → `/api/auth/login` with the installer-created
  credentials succeeds (MFA challenge issued, the normal flow — not a bug).
- **Via an actual browser driving `installer/index.html`** (v3.22.1):
  `binary_mode` correctly auto-advances past the Welcome/Dependencies steps
  (only Homebrew+Redis are checked, Python/npm/pip/frontend-build steps are
  skipped entirely) straight to Database, then Settings → Admin → Done
  completed normally, with the DB and admin user confirmed created on disk
  afterward.

## Running it yourself

```bash
bash deployment/build-binary.sh            # app binary -> deployment/dist-binary/zenithgrid/zenithgrid
bash deployment/build-installer-binary.sh  # installer   -> deployment/dist-binary/zenithgrid-installer
```

Requires `python3.12` on PATH and Xcode Command Line Tools (or another C
toolchain). To try a full fresh install: copy both
`deployment/dist-binary/zenithgrid/` (the whole directory) and
`deployment/dist-binary/zenithgrid-installer` into an empty directory, stop
anything else on port 8100, run `./zenithgrid-installer`, and open the
wizard URL it prints in a browser.
