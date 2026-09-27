#!/usr/bin/env bash
# Valkey (Redis) for ZenithGrid, run by zenithgrid-redis.service in zenith-box.
set -euo pipefail
exec /usr/bin/valkey-server /home/louis/zenithgrid-redis-data/valkey.conf
