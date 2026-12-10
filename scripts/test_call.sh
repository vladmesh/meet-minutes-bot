#!/bin/bash
# End-to-end test call without sending anything: the recorder joins URL with the bot profile, a second device of
# the same account (scripts/test_speaker.py on a profile copy) plays WAV, then `meet-minutes process` runs
# WITHOUT --live (the report goes to RUN/outbox.txt only).
#   scripts/test_call.sh LIVE_DIR TEST_CONFIG URL NAME [WAV] [SPEAK_MINUTES] [RECORD_MINUTES]
# TEST_CONFIG must have "live": false and no on_finish_command; the run goes to <runs_dir of TEST_CONFIG>/NAME.
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
LIVE=$(cd "$1" && pwd); CFG=$(cd "$(dirname "$2")" && pwd)/$(basename "$2"); URL=$3; NAME=$4
WAV=${5:-$LIVE/state/test-dialogue.wav}; SPEAK=${6:-3}; REC=${7:-5}
export MEET_MINUTES_CONFIG=$CFG PATH=$REPO/.venv/bin:$PATH
PY=$REPO/.venv/bin/python
read -r RUNS PROFILE LIVEFLAG < <($PY -I -c 'import json,sys; c=json.load(open(sys.argv[1]))
print(c.get("runs_dir","runs"), c.get("google_profile") or "-", c.get("live"))' "$CFG")
[ "$LIVEFLAG" = "False" ] || { echo "refusing: $CFG has live=$LIVEFLAG"; exit 2; }
cd "$LIVE"
R=$RUNS/$NAME
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
cp -a "$PROFILE" "$TMP/prof2"; rm -f "$TMP"/prof2/Singleton*
mkdir -p "$RUNS"
echo "$(date +%T) code $(git -C "$REPO" rev-parse --short HEAD), profile copied, run $R"
nice -n 5 xvfb-run -a -s "-screen 0 1280x800x24" meet-minutes record --url "$URL" --out "$R" --max-minutes "$REC" \
  > "$R.rec.log" 2>&1 & RP=$!
sleep 35
nice -n 5 xvfb-run -a "$PY" -I "$REPO/scripts/test_speaker.py" "$URL" "$TMP/prof2" "$WAV" "$SPEAK" > "$R.spk.log" 2>&1
echo "$(date +%T) speaker rc=$?"
wait $RP; echo "$(date +%T) recorder rc=$?"
meet-minutes process "$R" > "$R.proc.log" 2>&1; echo "$(date +%T) process rc=$?"
echo "captions lines: $(wc -l < "$R/captions.jsonl")"
echo "names: $(grep -o '"name": *"[^"]*"' "$R/captions.jsonl" | sort | uniq -c | tr '\n' ' ')"
echo "transcript lines: $(wc -l < "$R/transcript.txt")"
echo TEST_CALL_DONE
