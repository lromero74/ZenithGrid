#!/usr/bin/env bash
#
# prod-db-backup.sh — nightly full backup of the ZenithGrid production database.
#
# Host-agnostic: runs wherever prod currently lives (Lightsail :5432, fedora
# zenith-box :5433). All connection info comes from the environment, so this
# file contains NO secrets and is safe to commit:
#
#   DATABASE_URL  full asyncpg/SQLAlchemy URL (read from backend/.env by the
#                 systemd unit via EnvironmentFile; only host/port/db/user
#                 parts are used — the password travels inside the URL)
#   S3_BUCKET     backup bucket (REQUIRED: no default; set it in the environment or unit file)
#   S3_PREFIX     key prefix (default: zenithgrid)
#   AWS_SHARED_CREDENTIALS_FILE  600 file with the zenithgrid-db-backup keys
#                                (default: /home/ubuntu/.config/zenithgrid-backup/aws-creds)
#
# Layout in the bucket (lifecycle expiry is on the bucket, not here):
#   <prefix>/daily/zenithgrid-YYYY-MM-DD.dump   (kept 14 days)
#   <prefix>/weekly/zenithgrid-YYYY-Www.dump    (Sundays, kept 60 days)
#   <prefix>/wal/<SEGMENT>                      (WAL differentials, kept 15 days;
#                                               shipped by postgres archive_command)
#
# Exit non-zero on any failure so the systemd timer reports it.
set -euo pipefail

S3_BUCKET="${S3_BUCKET:?set S3_BUCKET to your backup bucket (no default is shipped)}"
S3_PREFIX="${S3_PREFIX:-zenithgrid}"
export AWS_SHARED_CREDENTIALS_FILE="${AWS_SHARED_CREDENTIALS_FILE:-$HOME/.config/zenithgrid-backup/aws-creds}"
: "${BACKEND_ENV:?BACKEND_ENV must be set (path to backend/.env)}"
# NOTE: extracted with grep, never sourced — backend/.env holds a multi-line
# PEM that neither shell sourcing nor systemd EnvironmentFile can handle.
DATABASE_URL="$(grep -i -m1 '^DATABASE_URL=' "$BACKEND_ENV" | cut -d= -f2- | tr -d '"' | xargs)"
: "${DATABASE_URL:?DATABASE_URL not found in $BACKEND_ENV}"

# pg_dump speaks libpq, not SQLAlchemy: strip the +asyncpg/+psycopg2 driver tag.
LIBPQ_URL="$(printf '%s' "$DATABASE_URL" | sed -E 's#^([a-z]+)\+[^:]+://#\1://#')"

STAMP="$(date -u +%F)"
if [ "$(date -u +%u)" = "7" ]; then
  SLOT="weekly/zenithgrid-$(date -u +%G-W%V).dump"
else
  SLOT="daily/zenithgrid-${STAMP}.dump"
fi
KEY="${S3_PREFIX}/${SLOT}"
TMP="$(mktemp /tmp/zenithgrid-backup.XXXXXX.dump)"
trap 'rm -f "$TMP"' EXIT

echo "dumping zenithgrid -> $TMP"
pg_dump --dbname="$LIBPQ_URL" -Fc -f "$TMP"

echo "uploading s3://${S3_BUCKET}/${KEY}"
aws s3 cp "$TMP" "s3://${S3_BUCKET}/${KEY}" --only-show-errors

echo "verifying"
aws s3api head-object --bucket "$S3_BUCKET" --key "$KEY" \
  --query '{Size:ContentLength}' --output text

echo "BACKUP-OK s3://${S3_BUCKET}/${KEY}"
