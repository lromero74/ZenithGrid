# PRP: GUI Web Installer for ZenithGrid

**Status:** Draft for review
**Date:** 2026-06-30
**Feature:** A polished, local **web-based setup wizard** — `python3 setup.py --gui`
launches a small localhost server that walks a new user through installation in a
browser (OS check → dependencies with live progress → DB choice → `.env` → admin
user → optional services → launch), instead of (or alongside) the existing CLI
wizard. Lowers the barrier for non-technical self-hosters.

---

## Context & Goal

### The problem
`setup.py` today is a 5,200-line **interactive CLI wizard**. It works, but a terminal
walkthrough intimidates non-technical users. Best-in-class self-hosted apps
(WordPress, Nextcloud, Ghost, Home Assistant) ship a **first-run web installer** —
you run one command, a browser opens, and a friendly GUI does the rest. That
accessibility is a direct driver of adoption (and a commercialization lever — see
`COMMERCIALIZATION.md`).

### Goal / definition of done
- `python3 setup.py --gui` opens a browser to a local wizard that completes a full
  from-scratch install with **zero terminal interaction after launch**.
- Every CLI step has a GUI equivalent, driven by the **same** underlying functions
  (one source of truth — the CLI and GUI must never diverge).
- It looks polished (matches the app's dark Tailwind aesthetic) and shows **live
  progress** for the slow steps (pip install, npm install).
- Works on a **clean machine** (no Python deps pre-installed), macOS + Linux.
- The CLI wizard remains fully functional (`--gui` is additive, default stays CLI
  or we add a `--cli` flag — decide in Phase 0).

### How leading platforms do it
- **Localhost-bound** server (never exposed), **one-time token** in the URL so other
  local processes can't drive it, **auto-shutdown** after completion.
- Self-contained static frontend (no build step — because the installer runs
  *before* `npm install`).

---

## The hard constraint (and the key design decision): bootstrap
The installer's web server must run **before** dependencies are installed — so it
can't import FastAPI/uvicorn (those get installed by the wizard). Two options:

- **A — stdlib-only server (recommended).** Use Python's `http.server` /
  `BaseHTTPRequestHandler` (always available) to serve the static wizard + a tiny
  JSON API, with Server-Sent Events for streaming pip/npm progress. Zero
  dependencies, true clean-machine bootstrap.
- **B — pip-install FastAPI first.** Simpler API code, but installs 2 packages
  before the user has chosen anything, and muddies the "nothing installed yet" story.

**Decision: Option A.** The installer is dependency-free; the app's real FastAPI
stack is installed *by* the wizard.

### The frontend
A **single self-contained `installer/index.html`** — vanilla JS + **Tailwind via
CDN** (no build, no npm) — styled to match the app's dark theme. Multi-step wizard
with progress bars, inline validation, and a final "Launch ZenithGrid" → access URL.
(Optional later: a pre-built React bundle, but vanilla keeps the zero-dep promise.)

---

## Implementation Blueprint

### Phase 0 — Refactor for one source of truth
Extract `setup.py`'s step logic into **`setup_steps.py`** — pure, UI-agnostic
functions returning structured status (no `print`/`input`):
`check_prerequisites()`, `create_venv()`, `install_python_deps()` (yields progress),
`install_frontend_deps()` (yields progress), `initialize_database(db_config)`,
`write_env(config)`, `create_admin_user(...)`, `seed_rbac_defaults(...)`,
`install_services(...)`. The CLI wizard and the web API both call these. (This also
makes `setup.py` far more testable.)

### Phase 1 — Local installer server (`setup.py --gui`)
- Bind `http.server` to `127.0.0.1:<free-port>`, mint a one-time token, print/open
  `http://127.0.0.1:<port>/?token=...`, auto-open the browser.
- Routes (token-checked): `GET /` (the wizard), `GET /api/state`,
  `POST /api/check`, `GET /api/install-deps` (SSE stream), `GET /api/install-frontend`
  (SSE), `POST /api/configure-db`, `POST /api/write-env`, `POST /api/create-admin`,
  `POST /api/install-services`, `POST /api/launch`. Each delegates to `setup_steps`.
- Auto-shutdown after `/api/launch` (or on idle timeout).

### Phase 2 — The wizard UI (`installer/index.html`)
Steps: **Welcome/prereqs → Dependencies (live log) → Database (SQLite vs
PostgreSQL) → Configuration (.env: API keys, ports) → Admin account → Services
(optional systemd/launchd) → Done (launch + URL)**. Tailwind dark theme, progress
bars wired to the SSE endpoints, client-side validation, friendly error surfaces.

### Phase 3 — Polish & cross-platform
Browser auto-open per-OS, port-in-use handling, resumability (re-running detects a
partial install via `/api/state`), graceful fallback message if the browser can't
open (print the URL).

---

## Files Created / Modified
- `setup_steps.py` (new) — UI-agnostic step functions (extracted from setup.py).
- `setup.py` (modify) — `--gui` flag launches the server; CLI wizard now calls
  `setup_steps`. **Net reduction** in setup.py size.
- `installer/index.html` (new) — the self-contained wizard (Tailwind CDN + vanilla JS).
- `installer/web_server.py` (new) — the stdlib localhost server + SSE + token auth.
- `backend/tests/test_setup_steps.py` (new) — unit tests for the extracted steps
  (mock subprocess/db); plus an SSE/route smoke test for the server.

**DB:** none. **New runtime deps:** none (installer is stdlib-only).

## Validation Gates
```bash
# stdlib only — installer imports must not require third-party packages
python3 -c "import installer.web_server"   # in a bare interpreter (no venv)
# step functions unit-tested (mock subprocess + sqlite)
cd backend && ./venv/bin/python3 -m pytest tests/test_setup_steps.py -v
# CLI parity: the CLI wizard still completes (existing manual/scripted path)
python3 setup.py --help
# clean-machine smoke: in a fresh container/VM, `python3 setup.py --gui` → full install
```

## Commercialization Check
- [x] Works for many users — directly lowers the self-host barrier (adoption).
- [x] Credentials handled securely — localhost-only, one-time token, `.env` chmod 600.
- [x] Would users value it — a friendly installer is a common paid-product expectation.
- [x] Differentiates — most retail trading bots have no clean self-host installer.

## Rollback Plan
Additive: `--gui` is a new path; the CLI wizard is preserved (and improved by the
refactor). If the web installer misbehaves, users fall back to `python3 setup.py`
(CLI). Phase 0's refactor is the only change to the existing path — covered by
`test_setup_steps.py` and the existing `test_setup_schema_parity.py`.

## Open Questions (resolve in Phase 0)
1. Default mode: keep CLI default + `--gui` opt-in, or make GUI default + `--cli`?
2. Stream pip via SSE line-by-line, or poll a status endpoint? (SSE is nicer.)
3. Ship a pre-built React installer bundle later for richer UI, or keep vanilla?

## Quality Score
**7/10** for one-pass. The step-extraction refactor and the wizard UI are
well-understood; the main risk is the stdlib SSE server + cross-platform browser
launch and clean-machine bootstrap testing (needs a fresh VM/container to verify).
