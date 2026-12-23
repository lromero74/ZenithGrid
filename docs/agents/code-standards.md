# Code standards

## Code Standards

### File & Function Limits
- **Files**: Max ~1200 lines. Beyond that, split into logical modules.
- **Functions**: Aim for under 50 lines with a single responsibility.
- **Line length**: 120 chars (Python), 100 chars (TypeScript).

### Architecture Layers
```
backend/app/
├── models.py              # SQLAlchemy ORM definitions
├── database.py            # Async engine, session, Base
├── config.py              # Pydantic settings
├── services/              # Business logic, background tasks
├── strategies/            # Trading strategy implementations
├── trading_engine/        # Order execution, position management
├── exchange_clients/      # Exchange API integrations
├── routers/               # FastAPI endpoints (depend on services, never the reverse)
├── bot_routers/           # Bot CRUD sub-routers
└── position_routers/      # Position management sub-routers

frontend/src/
├── pages/                 # Top-level route components
├── components/            # Reusable UI components
├── contexts/              # React Context providers (Auth, Account, Theme)
├── hooks/                 # Custom React hooks
└── services/              # API client modules
```

**Dependency direction**: models → services → routers. Never import upward.

### Naming Conventions
- Python: `snake_case` functions/variables, `PascalCase` classes, `UPPER_SNAKE_CASE` constants
- TypeScript: `camelCase` functions/variables, `PascalCase` components/types
- Branches: `feature/description`, `fix/description`
- Commits on tag: `vX.Y.Z: concise summary`

## Consult the symbol registry before adding a function (HARD RULE)

Before writing a new function or method, check whether one already exists and
reuse/extend it instead of re-implementing — duplicated logic drifts and rots.

This repo ships a **live symbol registry** that scans `backend/app` with Python's
`ast` on every run, so it can never go stale:

```bash
python scripts/symbol_registry.py --check <name>   # where is <name> already defined?
python scripts/symbol_registry.py --duplicates     # module-level names defined in >1 file
python scripts/symbol_registry.py --write          # regenerate snapshot after add/rename/remove
python scripts/symbol_registry.py --verify         # exit non-zero if snapshot is stale
```

- Run `--check <name>` **before** adding a function. If a suitable one exists,
  reuse it. (Note many same-named functions are legitimate — e.g. a router
  endpoint delegating to a same-named service method — so `--duplicates` is
  advisory, not a hard gate.)
- The browsable snapshot is `docs/symbol_registry.json`;
  `backend/tests/test_symbol_registry.py` fails if it drifts from a live scan, so
  regenerate it (`--write`) whenever you intentionally add, rename, or remove a
  function.
- When duplication is genuinely unavoidable (e.g. a calc on both the Python and
  TypeScript sides), make one side authoritative and add a parity test.
