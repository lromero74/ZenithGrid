# Reference documents

## Key Documentation

| Document | Purpose |
|----------|---------|
| `docs/architecture/index.json` | Version, stack, data flow, multi-user isolation |
| `docs/architecture/backend.json` | Routers, models, services, strategies, migrations |
| `docs/architecture/frontend.json` | Pages, components, contexts, hooks |
| `docs/ARCHITECTURE.md` | Architecture narrative |
| `docs/DOMAIN_KNOWLEDGE.md` | Trading domain: BTC budget calculation, AI allocation flow, signal process |
| `docs/NEWS_CONTENT_ARCHITECTURE.md` | News/video system rules |
| `docs/DEVELOPMENT_GUIDELINES.md` | Dev setup guide |
| `COMMERCIALIZATION.md` | SaaS roadmap |
| `CHANGELOG.md` | User-facing version history |
| `docs/HANDOFF.md` | Current plan, what is in flight, what is next |
| `docs/DEPLOYMENT.md`, `docs/PRODUCTION_HOST_SWITCH.md` | Production topology and host moves |
| `docs/RUST_MIGRATION_PLAN.md` | Rust migration plan and open ToDos |
| `docs/CRITICAL_PATH_TESTING.md` | Test selection by code |
| `docs/DB_BACKUPS.md` | Backups and WAL |
| `docs/AGENT_ROLES.md`, `docs/AGENT_SEATS.md`, `docs/SEAT_PROFILES.md` | Agent contracts and seat setup |

## Commercialization Mindset

When building features, always ask:
1. Does this work for multiple users, not just one?
2. Are credentials stored securely (encrypted, not in code)?
3. Would users pay for this feature?
4. Does it differentiate from existing platforms?

See `COMMERCIALIZATION.md` for the full roadmap.
