"""Configuration: one JSON file plus secrets from the environment (or a .env file).

Lookup order for the config file: --config, $MEET_MINUTES_CONFIG, ./config.json.
Secrets never live in the JSON file; they are read from environment variables, which may be
loaded from a .env file next to the config (see .env.example).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS: dict = {
    # Where run directories (audio, transcript, report) are created.
    "runs_dir": "runs",
    # Time zone used to name run directories and to look up calendar events.
    "timezone": "UTC",
    # Meeting.
    "meet_url": None,
    "meeting_title": "Weekly sync",
    "participants": [],
    "bot_name": "Meeting recorder",
    "google_profile": None,
    "proxy": None,
    "admit_timeout_minutes": 20,
    "join_retry_minutes": 20,
    "max_minutes": 120,
    # Click "Admit" for people who knock (only works when the bot's account may admit, e.g. it hosts the call).
    "admit_guests": False,
    # Live captions: log who speaks when (Meet display names) into captions.jsonl and label the transcript.
    "captions": True,
    "captions_language": None,  # Meet caption language code, e.g. "ru"; defaults to "language"
    # Meet display name fragment -> participant, for names the automatic match misses: {"Sasha": "Alex"}.
    "speaker_aliases": {},
    # The group's own words: "Term" or "how it is misheard -> Term"; a hint for STT and the report.
    "glossary": [],
    # Optional Google Calendar lookup (needs the "calendar" extra).
    "calendar": None,
    # Speech to text: any OpenAI-compatible /audio/transcriptions endpoint.
    "stt_base_url": "https://api.groq.com/openai/v1",
    "stt_model": "whisper-large-v3-turbo",
    "stt_fallback_model": "whisper-large-v3",
    "language": "en",
    "chunk_seconds": 300,
    # Report.
    "report_language": None,  # defaults to "language"
    "report_prompt_file": None,  # custom prompt template; default: meet_minutes/prompts/report.<lang>.txt
    "llm": {"backend": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    # Delivery.
    "telegram_chat_id": None,
    "telegram_chat_link": None,
    # "HTML": names and section headings in bold (the report text is escaped); null: plain text.
    "telegram_parse_mode": "HTML",
    "live": False,
    # Optional shell hook run after every scheduled run, with RUN_DIR and RUN_STATUS in its environment.
    "on_finish_command": None,
}

SECRET_KEYS = ("STT_API_KEY", "LLM_API_KEY", "TELEGRAM_BOT_TOKEN")


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ without overriding variables already set."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def config_path(explicit: str | None = None) -> Path:
    return Path(explicit or os.environ.get("MEET_MINUTES_CONFIG") or "config.json").expanduser()


def load(explicit: str | None = None) -> dict:
    path = config_path(explicit)
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.is_file():
        user = json.loads(path.read_text())
        for key, value in user.items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    load_dotenv(path.parent / ".env")
    base = path.parent.resolve()
    for key in ("runs_dir", "google_profile", "report_prompt_file"):
        if cfg.get(key):
            p = Path(cfg[key]).expanduser()
            cfg[key] = str(p if p.is_absolute() else base / p)
    cfg["_path"] = str(path)
    return cfg


def secret(name: str, required: bool = True) -> str | None:
    value = os.environ.get(name)
    if required and not value:
        raise SystemExit(f"{name} is not set (environment or .env next to the config)")
    return value
