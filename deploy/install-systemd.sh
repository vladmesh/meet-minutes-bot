#!/bin/sh
# Render deploy/systemd/*.in into systemd user units and reload systemd.
#   deploy/install-systemd.sh --live DIR --on-calendar SPEC [--name NAME] [--pre CMD] [--enable]
# --live: data dir (config.json, .env, secrets/, state/, runs/); --name: unit name (default meet-minutes);
# --pre: command for ExecStartPre= (e.g. deploy/paseka/mksecrets.py); --enable: enable --now the timer.
# The code path is this checkout; an existing enabled timer stays enabled.
set -eu
REPO=$(cd "$(dirname "$0")/.." && pwd)
NAME=meet-minutes LIVE= CAL= PRE= ENABLE=
while [ $# -gt 0 ]; do
  case $1 in
    --live) LIVE=$(cd "$2" && pwd); shift 2 ;;
    --on-calendar) CAL=$2; shift 2 ;;
    --name) NAME=$2; shift 2 ;;
    --pre) PRE=$2; shift 2 ;;
    --enable) ENABLE=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$LIVE" ] && [ -n "$CAL" ] || { echo "need --live DIR and --on-calendar SPEC" >&2; exit 2; }
systemd-analyze calendar "$CAL" >/dev/null
DST=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
mkdir -p "$DST"
esc() { printf '%s' "$1" | sed 's/[\\&|]/\\&/g'; }
PRELINE=
[ -n "$PRE" ] && PRELINE="ExecStartPre=$PRE"
for kind in service timer; do
  sed -e "s|@REPO@|$(esc "$REPO")|g" -e "s|@LIVE@|$(esc "$LIVE")|g" \
      -e "s|@ON_CALENDAR@|$(esc "$CAL")|g" -e "s|^@PRE@\$|$(esc "$PRELINE")|" \
      "$REPO/deploy/systemd/meet-minutes.$kind.in" > "$DST/$NAME.$kind.tmp"
  mv "$DST/$NAME.$kind.tmp" "$DST/$NAME.$kind"
  echo "wrote $DST/$NAME.$kind"
done
systemd-analyze --user verify "$DST/$NAME.service" "$DST/$NAME.timer" || true
systemctl --user daemon-reload
[ -n "$ENABLE" ] && systemctl --user enable --now "$NAME.timer"
systemctl --user list-timers "$NAME.timer" --no-pager || true
