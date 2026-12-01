# Contributing to ZenithGrid

This is the open core of ZenithGrid, licensed under AGPLv3. By contributing
you agree your work will be distributed under the same license. (A commercial
license for proprietary use is offered separately — see COMMERCIAL-LICENSE.md.)

## Setup

- Python: use the project venv — `backend/venv/bin/python3` (never bare `pip`).
- Frontend: `npm ci --prefix frontend` (requires the public SharedGames package).
- Secret guard (required): `brew install gitleaks`, then opt in once per clone:
  `git config core.hooksPath .githooks`. Commits that stage secrets are blocked.

## Before you push

- Run the affected tests: `python3 scripts/select_tests.py --run`
  (full suite on demand: `--full --run`).
- Lint: `flake8 --max-line-length=120` for Python, `npx tsc --noEmit` for TypeScript.
- Tests must pass with zero failures and zero warnings.
- Never commit secrets, `.env` files, exchange API keys, or trading databases.
  If you suspect a leak, tell us privately (see SECURITY.md) — do not open
  a public issue with the value in it.

## Money rules (hard requirements for trading code)

- Every balance, position, budget, P&L, or cache calculation must be scoped to
  a single `account_id` — never just `user_id`, never unscoped.
- Financial formulas live in exactly one place; the backend is authoritative
  over any frontend copy, with a parity test when both sides compute it.

## Pull requests

- Branch from `main` (`feature/…`, `fix/…`). Keep the diff focused; one concern
  per PR. Describe what changed and why, list the tests you ran, and note
  anything you could not verify.
