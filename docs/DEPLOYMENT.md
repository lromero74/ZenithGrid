# Production Deployment

> **Current production topology:** `fedora.local` runs ZenithGrid inside the
> `zenith-box` Distrobox. Do not use the retired Lightsail deployment scripts or
> service names.

## Tagged release procedure

1. Merge the reviewed release branch into `main`, create and push the annotated
   version tag, and confirm the checkout is clean.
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
