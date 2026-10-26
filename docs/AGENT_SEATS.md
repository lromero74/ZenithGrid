# Agent seats (tmux)

Roles and contracts: [AGENT_ROLES.md](AGENT_ROLES.md). How to launch a seat for each model family: [SEAT_PROFILES.md](SEAT_PROFILES.md).

Every working agent runs in a tmux session named `harness-<room>-<room-agent-id>`
so any orchestrator (Claude, Codex, a human) can find, read and drive it. The
orchestrator's own seat is exempt. Room: `zenithgrid`
(`bash ~/.claude/skills/agent-bridge/room.sh status zenithgrid` is the live
roster; this table is only the tmux map and can drift).

| tmux session | room id | model | role |
|---|---|---|---|
| `harness-zenithgrid-claude-haiku-paper` | claude-haiku-paper | Haiku | coder |
| `harness-zenithgrid-claude-haiku-decision` | claude-haiku-decision | Haiku | coder |
| `harness-zenithgrid-claude-haiku-lease` | claude-haiku-lease | Haiku | retired; hand work to the coders above |
| `harness-zenithgrid-claude-haiku-products` | claude-haiku-products | Haiku | retired; hand work to the coders above |
| `harness-zenithgrid-freebuff` | freebuff | freebuff | coder |
| `harness-zenithgrid-freebuff-reviewer` | freebuff-reviewer-2 | freebuff | reviewer; its GO needs an orchestrator cross-review |
| `harness-zenithgrid-claude-sonnet-reviewer` | claude-sonnet-reviewer | Sonnet | standby reviewer |

## Driving a seat

```bash
tmux ls | grep harness-zenithgrid                       # find seats
tmux capture-pane -t harness-zenithgrid-freebuff -p | tail -30   # read it
tmux send-keys -t harness-zenithgrid-freebuff -l "one-line brief"   # type
tmux send-keys -t harness-zenithgrid-freebuff Enter                 # submit
tmux attach -t harness-zenithgrid-freebuff               # human takeover
```

Send one-line briefs; the pane shows "working..." while busy. Prefer room
messages (`room.sh post`) for assignments and use tmux only to read, nudge or
restart a seat. Starting a new seat: create the session with the harness name
first (`tmux new-session -d -s harness-zenithgrid-<id> -c <dir> '<cli>'`), then
have the agent `room.sh join zenithgrid auto ...` and use the id it prints.
Seats never merge, tag or deploy; the orchestrator does.
