#!/bin/sh
# on_finish_command for a Paseka host: log the outcome of every scheduled run to LIVE/runs/status.log and
# tell the secretary through the owner inbox (event id <prefix>:<date>:<status>, see notify.py).
# config.json: "on_finish_command": "<checkout>/deploy/paseka/on_finish.sh"
LIVE=${MEET_MINUTES_LIVE:-$PWD}
HIVE=${PASEKA_HIVE_DIR:-$HOME/.local/share/paseka/hive/current}
mkdir -p "$LIVE/runs"
echo "$(date -Is) $RUN_STATUS $RUN_DIR" >> "$LIVE/runs/status.log"
exec "$HIVE/venv/bin/python" -I "$(dirname "$0")/notify.py"
