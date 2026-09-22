# Production Deployment

> **Current production topology:** `fedora.local` runs ZenithGrid inside the
> `zenith-box` Distrobox. Do not use the retired Lightsail deployment scripts or
> service names.

## Tagged release procedure

1. Merge the reviewed release branch into `main`, create and push the annotated
   version tag, and confirm the checkout is clean. Bump the `version`/`updated`
   header in `docs/architecture/index.json` to the tag and verify with
   `python scripts/check_version_consistency.py` (exit 0).
2. Build the frontend **off-host** from the tagged checkout. Use an isolated
   output directory, never the live production `dist` directory:

   ```bash
   VERSION=vX.Y.Z
   (cd frontend && npm run build -- --outDir "releases/$VERSION")
   rsync -a --delete "frontend/releases/$VERSION/" \
     "fedora.local:~/ZenithGrid/frontend/releases/$VERSION/"
   ```

3. Fast-forward the Fedora checkout to the exact tag, activate the immutable
   frontend release, and restart the manager:

   ```bash
   ssh fedora.local 'cd ~/ZenithGrid && git pull --ff-only origin main && \
     git fetch origin refs/tags/vX.Y.Z:refs/tags/vX.Y.Z && \
     test "$(git describe --tags --exact-match)" = "vX.Y.Z" && \
     bash deployment/activate-frontend-release.sh vX.Y.Z && \
     systemctl --user restart zenithgrid-local.service'
   ```

4. Verify both role endpoints report the deployed version and expected role:

   ```bash
   ssh fedora.local 'curl -fsS http://127.0.0.1:8100/api/health && \
     curl -fsS http://127.0.0.1:8101/api/health'
   ```

The explicit tag fetch is required: a branch pull may leave the release tag absent.
The manager retries trader startup every 10 seconds; a previous leader lease may
briefly block it until expiry (default 30 seconds). Inspect logs and TTL read-only;
never delete the lease or bypass fencing. Verify both endpoints after startup.
For stream releases, also verify fresh stream health and account-scoped bot
telemetry after the new trader's start time; stale Redis counters are not proof
that the new process has evaluated pairs.

## Migrations and rollback

- For a migration, back up the database and stop `zenithgrid-local.service`
  before running it. Start the manager only after migration success.
- To roll back only the frontend, run
  `ssh fedora.local 'cd ~/ZenithGrid && bash deployment/activate-frontend-release.sh --rollback'`.
- To roll back backend code, deploy the previous tagged checkout using the same
  procedure; do not invoke `deployment/ship-lightsail.sh`.

## Operational commands

- Manager logs: `ssh fedora.local 'journalctl --user -u zenithgrid-local.service -f'`
- Stream acceptance/resource checks run in the Distrobox from
  `/home/louis/ZenithGrid/backend`, with `.env.banmonitor` loaded.

## Watchdog startup grace

`deployment/zenithgrid-watchdog.sh` probes both web and trader health. The Fedora
watchdog timer may run every 30 seconds, but the script allows an active manager
180 seconds from startup before attempting recovery. This covers normal startup,
the previous trading-leader lease expiry, and the manager's 10-second trader retry.
An activating or intentionally stopped manager is left alone.

After an unhealthy manager has exhausted startup grace, each watchdog invocation
restarts `zenithgrid-local.service` once and polls both health endpoints every five
seconds for up to another 180 seconds. Failed recovery exits with an error for log
inspection; it does not recycle containers, alter leases, or restart other apps.
`ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS` may override the default with an integer
from 1 to 3600, but production should retain enough time for startup and lease expiry.

Before the first deployment of this tracked script, preserve any pre-existing
untracked host watchdog script outside the checkout so Git can fast-forward.
Keep the existing watchdog unit/timer configuration; pause its timer and any running
watchdog while replacing the script, then restore the timer after both application
health endpoints pass. Updating this shell script alone does not require restarting
the application manager.

## Per-bot streaming preference

The bot editor saves `strategy_config.streaming_enabled`. New UI-created bots
save `true` unless switched off. Editing an older bot without this field preserves
its existing server enrollment until the user chooses a preference. Explicit
`false` requests scheduled polling, including for a previously enrolled canary.

Streaming execution still requires `STREAM_MARKET_DATA_ENABLED=true`,
`STREAM_SHADOW_MODE=false`, and `STREAM_EXECUTION_ENABLED=true`, plus an active
supported Coinbase or paper CEX account and a stream-supported strategy. An
explicit bot opt-in can enroll its exact account/bot/category scope without adding
an environment canary route. The legacy canary list applies only when the bot has
no saved preference. Unsupported accounts/strategies and globally disabled stream
execution use REST polling; an outage on an enrolled live stream does **not**
automatically transfer execution to polling.

Preference changes use the normal invalidation listener and periodic subscription
reconciliation; they do not require a service restart. New entries wait for
complete candle history and valid ownership. Handback to polling honors live
leases and in-flight entry attempts. Existing deals retain their normal DCA/exit
management. Verify fresh exact-account bot telemetry and indicator logs after
changing a preference; a checked switch alone does not prove evaluation progress.
