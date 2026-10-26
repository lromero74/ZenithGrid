# Seat profiles: how to add a seat for each model family

For orchestrators. Read [AGENT_ROLES.md](AGENT_ROLES.md) (contracts, cost discipline) and
[AGENT_SEATS.md](AGENT_SEATS.md) (tmux naming) first. Prices are per million tokens
(input/output) as of 2026-10-26: Anthropic's pricing page for Claude; third-party
aggregators for the others (re-check before relying on them). "Tested" means it was used
this way in the zenithgrid room; "untested" means recommended, not yet tried.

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

## freebuff (free; MiMo v2.6 Flash Fast)

`freebuff` in the target directory (cwd = repo root for a reviewer, the task's worktree for
a coder), then paste the one-line brief. Good as breadth reviewer and for tightly
specified coding; its GO is advisory until the orchestrator cross-reviews. The harness
**releases a session near the one-hour mark** ("This session was released. Choose a
model..."): the pane shows it while the room still says ACTIVE. Restart from the launch
file (kill the tmux session, recreate, re-brief, `rejoin`), and cycle it gracefully
(push WIP, checkpoint) before the limit. It tends to stop re-arming its watcher: audit it.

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
- Coder seats (Haiku, Luna, freebuff, Muse, opencode) run at low effort and start a fresh
  session per item. Carry state through the
  claim, the branch and the room, not through a long-lived session.
