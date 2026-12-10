# meet-minutes-bot

A small self-hosted bot for a recurring group call on Google Meet, made for mastermind groups and
other accountability groups. It joins the call, records the audio, takes the speakers' names from
Meet's live captions, transcribes the call with any Whisper-compatible speech-to-text API, asks an
LLM for short per-person minutes ("planned / done / not done / next") and posts them to a Telegram
chat.

It was built for a weekly mastermind group, where each member reports what they promised, what they
did and what they plan next. Every weekly report is compared with the previous one, so promises that
were not kept show up.

```
systemd timer -> meet-minutes run
   |-- optional: Google Calendar lookup of the event and its Meet link
   |-- recorder: Chromium (Playwright, headful under Xvfb) joins the call and records the remote
   |             WebRTC audio inside the page (no PulseAudio needed) -> runs/<date>/audio.webm;
   |             it turns on Meet's live captions and logs who speaks when -> captions.jsonl
   |-- transcribe: ffmpeg splits the audio, an OpenAI-compatible /audio/transcriptions API
   |               (Groq, OpenAI, a local whisper server, ...) -> transcript.txt
   |               ("[0:12:03] Alice Smith: text", names from the caption timeline)
   |-- report: an LLM (OpenAI-compatible API or any CLI such as `claude -p`) -> report.txt
   '-- send: Telegram Bot API sendMessage (or outbox.txt in dry mode)

optional assistant ("assistant": {"enabled": true}):
   |-- in the call: "<bot name>, ..." in the live captions -> an LLM answer from all the calls -> Meet chat (text)
   '-- meet-minutes chat: the Telegram bot answers when it is mentioned, replied to or called by name
```

## Limitations

- **Speaker names come from Meet's live captions.** The recorder turns captions on (in the
  `captions_language`, by default `language`) and logs each caption block with the speaker's Meet
  display name. Each speech-to-text segment gets the name of the caption block it overlaps in time.
  The words themselves still come from speech-to-text, which is more accurate than captions. Display
  names are mapped to the names in `participants` ("Alexander P." -> "Alex", Latin and Cyrillic
  spellings match each other); add `speaker_aliases` for nicknames the match misses. Lines
  without a caption match have no name, and the LLM infers the speaker from context. If captions are
  unavailable (a language Meet does not caption, a changed UI), the bot records as before, without
  names. Turn captions off with `"captions": false`.
- Google Meet only. The join flow depends on the Meet UI in English; if Google changes button labels,
  update `JOIN_LABELS` in `meet_minutes/recorder.py`.
- Someone in the call has to admit the bot unless its Google account is invited to the event.
  Anonymous guests are often refused, so a signed-in bot account (see below) is strongly recommended.
- Google may ask a signed-in profile to verify the account again from time to time, especially from
  data-center IPs. `proxy` lets the browser use a residential connection.
- Tell the other participants that the call is recorded. Recording laws differ by country.

## Install

Requirements: Python 3.10+, ffmpeg, Xvfb (for a server without a display), and a Telegram bot.

```sh
git clone https://github.com/vladmesh/meet-minutes-bot.git ~/meet-minutes
cd ~/meet-minutes
python3 -m venv .venv
.venv/bin/pip install -e .            # add '.[calendar]' for the Google Calendar lookup
.venv/bin/playwright install --with-deps chromium
sudo apt install ffmpeg xvfb          # or your distribution's equivalent

cp config.example.json config.json
cp .env.example .env && chmod 600 .env   # fill in the keys
```

### Bot Google account

Create a separate Google account for the bot and invite it to the recurring event. Then sign it
into the bot's browser profile once:

```sh
.venv/bin/meet-minutes login          # opens Chromium with google_profile; sign in by hand
```

On a headless server, run this step over VNC or X forwarding, or sign in on a desktop and copy the
profile directory to the server. Check that the bot reaches the join button without joining:

```sh
xvfb-run -a .venv/bin/meet-minutes record --url https://meet.google.com/abc-defg-hij --out runs/probe --probe
```

### Telegram

Create a bot with @BotFather, put its token into `.env` as `TELEGRAM_BOT_TOKEN`, and add the bot to
the group. Set `telegram_chat_id` (for example `-1001234567890`) or `telegram_chat_link` (a link to
any message in the group, `https://t.me/c/<id>/<msg>`), then check it:

```sh
.venv/bin/meet-minutes check-chat
```

Reports are only posted when `"live": true`. Until then they go to `runs/<date>/outbox.txt`.

## Configuration

`config.json` holds no secrets. Keys go into `.env` next to it, or into the environment.

| key | meaning |
| --- | --- |
| `meet_url` | Meet link; also the fallback when the calendar event has none |
| `meeting_title`, `participants` | used in the speech-to-text hint and in the report |
| `bot_name` | the name shown when joining as an anonymous guest |
| `google_profile` | Chromium profile directory of the signed-in bot account |
| `proxy` | optional proxy for the browser, e.g. `socks5://127.0.0.1:1080` |
| `admit_guests` | click "Admit" for anyone who knocks (only when the bot's account may admit, e.g. it hosts the call) |
| `captions`, `captions_language` | log speaker names from Meet's live captions (default on; language defaults to `language`) |
| `speaker_aliases` | Meet display-name fragment -> participant, e.g. `{"Sasha": "Alex"}`, for names the automatic match misses |
| `glossary` | the group's own words: `"Term"` or `"how it is misheard -> Term"`; right forms go to STT as a hint (Whisper `prompt`), the whole list goes to the report prompt with the instruction to fix similar-sounding errors |
| `timezone` | names run directories and anchors the calendar window |
| `calendar` | optional: `{"token_file", "calendar_id", "query", "attendee_emails"}` (see `meet_minutes/gcal.py`) |
| `stt_base_url`, `stt_model`, `stt_fallback_model`, `language` | speech to text (`STT_API_KEY`) |
| `report_language`, `report_prompt_file` | prompt template (`meet_minutes/prompts/report.<lang>.txt`; `en` and `ru` included) |
| `llm` | report backend, see below |
| `telegram_chat_id` / `telegram_chat_link`, `live` | delivery (`TELEGRAM_BOT_TOKEN`) |
| `telegram_parse_mode` | `"HTML"` (default): the report is escaped, title, participants' names and short headings (`Планы:`) go in bold; plain text if Telegram rejects it. `null`: plain text |
| `on_finish_command` | optional shell hook after each scheduled run (`RUN_DIR`, `RUN_STATUS`), e.g. `examples/on_finish.sh` |
| `assistant` | questions about the calls in the Meet chat and in Telegram, see below and `meet_minutes/config.py` |

### Report backends

```jsonc
// Any OpenAI-compatible chat API (OpenAI, Groq, OpenRouter, a local vLLM or Ollama server); key in LLM_API_KEY
"llm": {"backend": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"}

// Any program that reads the prompt on stdin and prints the report, e.g. the Claude Code CLI
"llm": {"backend": "command", "command": ["claude", "-p", "--output-format", "text"]}
```

## Assistant: questions about the calls

With `"assistant": {"enabled": true}` the bot answers questions from everything it has: `report.txt` and
`transcript.txt` of every dated run (live captions for a run without a transcript yet), the files in
`assistant.extra_files`, the captions of the call in progress and the Telegram group history it logged.
Answers are short, name the date of the call every fact comes from, and say so when the records have no answer.
The LLM is the `llm` backend (or `assistant.llm`).

- **In the call.** Say the bot's name and the question: "Ботик, что Влад обещал на прошлой неделе?". The
  recorder watches the live captions for `assistant.wake_words` (list the ways speech recognition spells the
  name, e.g. `["ботик", "ботек", "бодик", "бутик", "бот", "bot"]`; a word matches with up to two extra letters),
  waits for the end of the sentence and posts the answer as a text message in the Meet chat. The bot never
  speaks. When the name was only mentioned ("ботик всё запишет"), the LLM answers SKIP and nothing is posted.
  Every request and answer is logged in `RUN/assistant.jsonl`. Turn it off with `"meet_chat": false`.
- **In Telegram.** `meet-minutes chat` long-polls the Bot API and answers in `assistant.chats` (default
  `telegram_chat_id`) when a message @mentions the bot, replies to its message, starts with `/ask` or contains
  a wake word, and in a private chat with the users of `assistant.private_users`. It logs the group's messages
  into `assistant.history_file`. Disable the bot's privacy mode in @BotFather (then re-add it to the group),
  otherwise Telegram only shows it mentions, replies and commands.
  **getUpdates serves one consumer per token**: the token in `assistant.token_env` must not be polled by any
  other program, or the two take updates from each other. List the token files of other pollers in
  `assistant.token_conflicts_with`; the bot refuses to start on such a token (exit 2) and stops at the first
  409 Conflict (exit 3) instead of fighting.
- `meet-minutes ask "question"` prints an answer; `meet-minutes chat --update update.json --dry-run` runs one
  (synthetic) Telegram update through the bot without sending anything.

## Running

```sh
meet-minutes run [--dry]              # the whole scheduled flow
meet-minutes record --out runs/X      # only join and record
meet-minutes process runs/X [--live]  # transcribe + report + send an existing recording
meet-minutes transcribe|report|send runs/X
meet-minutes ask "What did Alice promise last week?"   # the assistant, see above
meet-minutes chat                     # the Telegram assistant (long polling; a systemd service)
```

`run` finds the meeting (calendar or `meet_url`), joins with retries for `join_retry_minutes` (Meet
refuses knocks while the call is still empty), records until the call ends, everyone else leaves
or `max_minutes` passes, and then processes the recording.

### systemd timer

`deploy/systemd/` has templates of a user service and timer that start the bot a few minutes before a
weekly call; `deploy/install-systemd.sh` renders them with the paths of this checkout and of the data dir:

```sh
deploy/install-systemd.sh --live ~/meet-minutes --on-calendar 'Thu *-*-* 17:55:00 Europe/London' [--chat] --enable
loginctl enable-linger "$USER"        # keep user timers running without a login session
journalctl --user -u meet-minutes     # logs
```

See [deploy/README.md](deploy/README.md) for the server layout, the checks after a deploy and the test call.

## Development

```sh
pip install -e '.[dev]'
ruff check .
pytest                                    # unit tests on synthetic data, no network
xvfb-run -a python scripts/selftest_capture.py /tmp/selftest   # in-page recorder over a local WebRTC loopback
```

## License

[AGPL-3.0-only](LICENSE)
