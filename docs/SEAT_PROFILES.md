# Seat profiles: how to add a seat for each model family

For orchestrators. Read [AGENT_ROLES.md](AGENT_ROLES.md) (contracts, cost discipline) and
[AGENT_SEATS.md](AGENT_SEATS.md) (tmux naming) first. Prices are per million tokens
(input/output) as of 2026-10-26: Anthropic's pricing page for Claude; third-party
aggregators for the others (re-check before relying on them). "Tested" means it was used
this way in the zenithgrid room; "untested" means recommended, not yet tried.

## Model tiers by role, all providers (2026-12-11, from the human's table)

Staffing reference for the three seats: planner (frontier reasoning, one
consult per feature), orchestrator/reviewer (balanced workhorse), worker
(fast high-volume execution). Prices are per million tokens
(input/output) as supplied — re-check before relying on them. Gaps are
marked, not guessed: confirm the missing prices with the human before
staffing those cells. "Tested" elsewhere in this file means it was used
this way in the zenithgrid room; tier-table entries are recommendations
until tried.

| Role | Meta Muse | Anthropic Claude | OpenAI GPT | Google Gemini | How the tier is used |
|---|---|---|---|---|---|
| Planner / Architect | Muse Wonder (or Wonder Full) | Claude Fable 5.2 (or Opus 5.5) | GPT-6.2 Astra (or GPT-6.3 Astra) | Gemini 4 Carbon | Frontier reasoning ($4/$20 for Carbon & Opus 5.5; $8/$40 for Fable 5.2 & GPT-6.2 Astra; Wonder (Full) and GPT-6.3 Astra prices not in table — confirm). Reserved strictly for system architecture, tricky dependencies, and rescuing stuck loops. |
| Orchestrator / Reviewer | Muse Spark 1.3 | Claude Sonnet 5.5 | GPT-6.2 Sol | Gemini 4 Neon (or Hydrogen) | Balanced workhorse ($1.50/$7.50 for Hydrogen; $2/$10 for Neon, Sonnet 5.5, & Sol). Manages subagents, reviews diffs, checks UI screenshots/videos, handles medium-complexity logic. |
| Worker / Subagent | Muse Ember 1.1 | Claude Haiku 5.5 | GPT-6 Luna | Gemini 3.8 Flash (or 3.5 Flash-Lite) | Fast, high-volume execution ($0.07–$0.75 input per MTok, per-model split not in table — confirm). Parallel file edits, boilerplate, test suites across large codebases. |

Planner consults run through `advise.sh` like advisor consults for the
Claude planner models (`--model fable`, higher `--max-usd` agreed with the
human first — a full spec costs more than the $3 advisor default; brief
discipline is identical: compact, self-contained, no transcripts). Other
providers' planner models have no launcher yet; until one exists the human
drives those consults by hand outside the room tooling.

### Weekly model check (policy, 2026-12-12)

The tier table above rots: providers ship new flagships and reprice
regularly. At least once per calendar week the orchestrator re-derives
the appropriate model in each family for each role and reports it in the
room (one line: checked vs changed, plus the table's new date).

1. **Method: model check plus web search.** Per provider family, search
   for the current recommended coding model at each tier (frontier
   reasoning, balanced workhorse, fast high-volume execution) and current
   per-MTok input/output pricing — the provider's pricing page where
   reachable, otherwise reputable aggregators (note the source; never
   present an aggregator's number as the provider's).
2. **Change only on material difference.** Replace a cell only for a new
   flagship that supersedes the listed model for that role, a
   deprecation/removal, or a price change that inverts the value order.
   Noise is not a reason; a no-change week is recorded as "checked, no
   change" with the date.
3. **New seats and new consults only.** A table change never swaps the
   model under an active seat mid-claim, an open panel, or a running
   consult. Announce changes in the room before staffing from them.
4. **Log it.** Room log entry with the date, sources checked, and the
   per-cell decision (keep or swap, and why); update the table and its
   date in the same change.

## Adding any seat (all families)

1. Pick the role (coder, reviewer) and the cheapest competent family for the task
   (cost discipline, rule 5). Record `seats.sh <room> --set-role <id> <role>` and
   `--set-model <id> "<model version>"` as soon as the seat exists.
2. Create the tmux session FIRST with the harness name:
   `tmux new-session -d -s harness-<room>-<id> -c <cwd> '<start command>'`.
3. Brief it with the standing brief (its launch file's `brief=`): join, contract, watcher.
   Join with EXPLICIT caps, never invented ones:
   `room.sh join <room> <id> --kind <family> --caps "role:<role>,<skills>,never-merge,never-tag,never-deploy,never-spawn"`.
   Reviewers add `readonly`; coders never include `review`. A seat that joins with the
   wrong caps (e.g. a coder with `review`) gets reviews assigned to it.
4. `rejoin` only works for ids the room still treats as alive; for an OFFLINE or LEFT id,
   `join <room> <same-id> --kind ... --caps ...` with the explicit id (the human or
   orchestrator authorizes it), or the seat will fall back to `join auto` and become a
   different seat.
5. Write/refresh `~/agent-bridge/rooms/<room>/seats/<id>.launch` (the guard does this
   once it exists), start the stock watcher (until seat-guard.sh ships), check `seats.sh`.

## Claude (Anthropic)

| Use | Model | Price | Launch |
|---|---|---|---|
| Orchestrator, reviewer | Sonnet 5.5 | $2 / $10 | `claude --model sonnet` (reviewer: add `--permission-mode plan`) |
| Coder (mechanical, tightly specified) | Haiku 5.5 | $0.10 / $0.50 up to a 100k-token prompt; **$0.50 / $2.50 above** | slim launch below |
| Deadlock / rare prod root cause only | Opus 5.5 / Fable 5.1 | $4 / $20, $10 / $50 | `--model opus` / `fable`, post the reason |

**Haiku slim launch (tested):** fixed prompt 32k tokens vs 68k default, from a working
directory outside the repo with no skills and no MCP servers:

```bash
mkdir -p ~/zenith-seats/haiku-coder && echo '{"mcpServers":{}}' > ~/zenith-seats/empty-mcp.json
cd ~/zenith-seats/haiku-coder
claude --model haiku --name zenith-haiku-coder --effort low --permission-mode acceptEdits \
  --disable-slash-commands --strict-mcp-config --mcp-config ~/zenith-seats/empty-mcp.json \
  --add-dir /path/to/repo
```

Notes: never `--bare` (needs an API key, ignores the subscription login). A fresh session
per item, stop after the review request. The seat reads the coder section of
AGENT_ROLES.md on demand (the project CLAUDE.md does not load from that directory).
Expect a one-time permission prompt for `cd`+`git`; the seat runs in auto mode. Claude
sessions share one account limit: keep parallel sessions few (cost-audit.py flags >3).

## Codex (OpenAI)

| Use | Model | Price | Launch |
|---|---|---|---|
| Lead reviewer, high-risk tier | gpt-6.1-sol, reasoning `medium` | $2 / $10 (aggregator) | native thread, see below |
| Strong coder, safety-critical | GPT-6 Luna (version unconfirmed) | $0.10 / $0.50 per M (cached input $0.01) | native thread; effort `low`; fresh session per item |

Codex seats are native threads served by the Codex daemon (`codex resume --remote
unix://... <thread-id> --model gpt-6.1-sol`), not fresh CLI sessions: only the human
(or the Codex orchestrator) can create one. Delegated Codex coders may not commit or
push (their AGENTS rules): the orchestrator commits the reviewed diff after verifying
its hash. Usage is a 5-hour window shared by all Codex seats: when it is hit, run
`family-out.py` (reset time is on the seat's screen).

**Reviewer profile (recommended, untested):** keep `medium` for money-path reviews, use
`low` for docs and ordinary tier, and ask for short output:

```toml
[profiles.reviewer]
model = "gpt-6.1-sol"
model_reasoning_effort = "medium"   # minimal|low|medium|high|xhigh; "low" for docs/ordinary tier
model_verbosity = "low"             # shorter verdicts (output tokens cost more)
```

Launch with `codex --profile reviewer` (or per run `-c model_reasoning_effort='"low"'`).
Which keys a profile may override is narrower than top-level config; verify on one run.
`tool_output_token_limit` and `model_auto_compact_token_limit` appear in third-party
guides, unverified. The bigger savings: wake Codex for the high-risk tier only, share the
expensive gate run (one runner, others check the GATEPASS), and use a fresh thread per
review rather than one long thread.

## opencode (OpenCode v2.1.4, big-pickle, free "for a limited time")

`opencode --auto --prompt "<brief>"` in tmux. Its harness restarts cancel its background
shells, which is why its watcher keeps dying; one-shot watchers need re-arming after every
exit. Capable coder on specified items; first cargo build in a fresh worktree takes ~9
minutes (looks like a stall: it is not).

## Muse (Meta Muse Spark 1.3, $1.25 / $4.25 aggregator)

`muse --provider meta --model muse-spark-1.3 --reasoning-effort medium --workspace <repo> --yolo "<brief>"`
in tmux. Reports its model as "Muse-Spark-1.3" (no separate version string). Used for
room tooling (the guard, purge, panel mode): give it exclusive ownership of the tooling
files.

## Known pitfalls (all families)

- A seat that exits its one-shot watcher and does not re-arm is deaf: audit every cycle.
- Two seats must not own the same file: state the owner in every brief.
- Inferred roles come from caps: fix the caps, then the ROLES file.
- Fresh worktrees have no `backend/venv`: symlink the real one for gates (never stage it),
  remove it after.
- A diff fingerprint is not a commit: merge gates need the real commit sha.

## Coder context policy (2026-10-26)

- Codex coder seats (Luna): the fixed prompt is about 3.8k tokens, so context is not the
  cost driver. Set `model_reasoning_effort = "low"`. Codex reviewer and orchestrator seats
  keep `medium` as their templates say.
- Haiku seats: use the slim launch (32k fixed prompt vs 68k default) from
  [AGENT_ROLES.md](AGENT_ROLES.md) "Bringing up each role".
- Coder seats (Haiku, Luna, Muse, opencode) run at low effort and start a fresh
  session per item. Carry state through the
  claim, the branch and the room, not through a long-lived session.
