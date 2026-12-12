#!/bin/sh
# Home Assistant mounts add-on options at /data/options.json and persists /data.
set -e
export STATE_FILE="${STATE_FILE:-/data/state.json}"
exec python /app/sync.py "$@"
