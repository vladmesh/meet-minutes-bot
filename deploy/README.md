# Deploying meet-minutes-bot on a server

Everything the server runs comes from this checkout. The server keeps only data and secrets in a separate
data dir (`LIVE`): `config.json` (and optionally a test config), `.env`, `secrets/`, `state/` (the bot's Chromium
profile, test audio), `runs/`. Nothing in `LIVE` is code.

## Install / update

```sh
git -C ~/src/meet-minutes-bot pull --ff-only          # deploy = main
python -m venv .venv && .venv/bin/pip install -e '.[calendar]' && .venv/bin/playwright install chromium
deploy/install-systemd.sh --live ~/meet-minutes --name meet-minutes \
    --on-calendar 'Thu *-*-* 17:55:00 Europe/London' [--pre CMD] [--enable]
```

`install-systemd.sh` renders `deploy/systemd/meet-minutes.{service,timer}.in` into
`~/.config/systemd/user/<name>.{service,timer}` with the paths of this checkout and of `LIVE`, runs
`daemon-reload` and shows the next start. An already enabled timer stays enabled; `--enable` enables it.
The service sets `MEET_MINUTES_CONFIG=LIVE/config.json` and `MEET_MINUTES_LIVE=LIVE`.

## Paseka host (`deploy/paseka/`)

- `mksecrets.py` - `--pre` command: before every run rebuilds `LIVE/.env` and `LIVE/secrets/google-token.json`
  from the Paseka stash, e.g.
  `--pre "$PWD/.venv/bin/python -I $PWD/deploy/paseka/mksecrets.py --live LIVE"`.
- `mksecrets.py` also writes `CHAT_BOT_TOKEN` (the Telegram assistant's bot) from the stash record
  `MASTERMIND_BOT_TOKEN` when there is one, and never when it is the token of Paseka's own channel: `paseka-tg`
  long-polls that token, and a second poller would take the owner's messages away from the secretary. Set
  `"token_env": "CHAT_BOT_TOKEN"` and `"token_conflicts_with": ["~/.config/paseka/telegram.token"]` in
  `assistant`. Install the chat service with `--chat` (`<name>-chat.service`); without the token it exits 2
  and stays stopped.
- `on_finish.sh` - `on_finish_command` in `config.json`: appends the outcome to `LIVE/runs/status.log` and
  publishes an owner-inbox event `<prefix>:<date>:<status>` through `notify.py` (`NOTIFY_DRY_RUN=1` only prints it).

## Checks after a deploy

```sh
cd LIVE
# probe: opens the prejoin screen of the meeting, does not join
MEET_MINUTES_CONFIG=config.test.json xvfb-run -a meet-minutes record --url MEET_URL --out runs-test/probe --probe
# test call: config.test.json has "live": false, no on_finish_command, "admit_guests": true, a test meet_url
<checkout>/scripts/test_call.sh LIVE LIVE/config.test.json TEST_MEET_URL NAME
```

`test_call.sh` copies the bot profile, joins a second device of the same account with "Join here too" (never
"Switch here", which moves the recorder out), plays `state/test-dialogue.wav`, then runs `meet-minutes process`
without `--live`: the report only goes to `RUN/outbox.txt`. Check that `captions.jsonl` has speaker names and
`transcript.txt` has named lines.

Assistant without sending anything: `meet-minutes ask "вопрос"` (answer from all runs through the configured LLM),
`meet-minutes chat --update update.json --dry-run` (one synthetic Telegram update, prints the answer).

Signing the bot profile in again: start Chromium with `--remote-debugging-port=9334` on that profile and drive
it with `scripts/cdp_step.py`.
