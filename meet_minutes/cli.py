"""Command line: meet-minutes <command> [options]. See README.md."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config as config_mod
from . import gcal, report, telegram, transcribe


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def run_date(run: Path, explicit: str | None) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", run.name)
    return explicit or (f"{m.group(3)}.{m.group(2)}" if m else time.strftime("%d.%m"))


def process(run: Path, cfg: dict, live: bool, steps=("transcribe", "report", "send"), date=None) -> bool:
    date = run_date(run, date)
    if "transcribe" in steps:
        transcribe.transcribe(run, cfg)
    if "report" in steps:
        report.report(run, cfg, date)
    if "send" in steps:
        return telegram.send(run, cfg, live)
    return False


def meet_assistant(cfg: dict, run: Path):
    """The in-call assistant when the config enables it (it needs the live captions), else None."""
    a = cfg.get("assistant") or {}
    if not (a.get("enabled") and a.get("meet_chat") and cfg.get("captions", True)):
        return None
    from .assistant import MeetAssistant

    return MeetAssistant(cfg, run)


def record_once(cfg: dict, url: str, run: Path, max_minutes: int, probe: bool = False) -> int:
    from .recorder import record

    return record(url, run, name=cfg["bot_name"], profile=cfg.get("google_profile"), proxy=cfg.get("proxy"),
                  admit_timeout=int(cfg["admit_timeout_minutes"]) * 60, max_minutes=max_minutes, probe=probe,
                  captions=bool(cfg.get("captions", True)), admit_guests=bool(cfg.get("admit_guests")),
                  captions_language=cfg.get("captions_language") or cfg.get("language"),
                  assistant=None if probe else meet_assistant(cfg, run))


def hook(cfg: dict, run: Path, status: str) -> None:
    if not cfg.get("on_finish_command"):
        return
    env = dict(os.environ, RUN_DIR=str(run), RUN_STATUS=status)
    r = subprocess.run(cfg["on_finish_command"], shell=True, env=env, timeout=300)
    log(f"on_finish_command rc={r.returncode}")


def cmd_run(cfg: dict, a) -> int:
    """Scheduled run: find the meeting, record it (retrying the join), process, run the hook."""
    tz = ZoneInfo(cfg["timezone"])
    now = dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now(tz)
    start, end, url = now, now + dt.timedelta(minutes=int(cfg["max_minutes"])), cfg.get("meet_url")
    if cfg.get("calendar"):
        ev = gcal.find_event(cfg["calendar"], now)
        if not ev:
            log("no matching calendar event in the window, nothing to do")
            return 0
        start = dt.datetime.fromisoformat(ev["start"]["dateTime"])
        end = dt.datetime.fromisoformat(ev["end"]["dateTime"])
        url = gcal.meet_link(ev, cfg.get("meet_url"))
    log(f"meeting {start.isoformat()} - {end.isoformat()} link={'yes' if url else 'none'}")
    if a.dry:
        return 0
    run = Path(cfg["runs_dir"]) / start.astimezone(tz).strftime("%Y-%m-%d")
    run.mkdir(parents=True, exist_ok=True)
    if not url:
        hook(cfg, run, "no-link")
        return 0
    deadline = start + dt.timedelta(minutes=int(cfg["join_retry_minutes"]))
    max_minutes = max(30, int((end - now).total_seconds() / 60) + 45)
    attempt = 0
    while True:
        attempt += 1
        log(f"attempt {attempt}: recorder")
        rc = record_once(cfg, url, run, max_minutes)
        log(f"recorder rc={rc}")
        # Meet refuses knocks while nobody is in the call yet: retry until the deadline.
        if rc != 3 or dt.datetime.now(tz) > deadline:
            break
        time.sleep(60)
    if rc != 0:
        hook(cfg, run, "record-failed")
        return 1
    try:
        sent = process(run, cfg, bool(cfg.get("live")))
    except (SystemExit, Exception) as e:  # noqa: BLE001
        log(f"processing failed: {e}")
        hook(cfg, run, "process-failed")
        return 1
    hook(cfg, run, "sent" if sent else "done")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="meet-minutes", description=__doc__)
    ap.add_argument("--config", help="config JSON (default $MEET_MINUTES_CONFIG or ./config.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="scheduled run: find the meeting, record, transcribe, report, send")
    p.add_argument("--now", help="ISO time instead of now (testing)")
    p.add_argument("--dry", action="store_true", help="only find the meeting and print it")

    p = sub.add_parser("record", help="join a call and record it into RUN_DIR/audio.webm")
    p.add_argument("--url", help="Meet URL (default: config meet_url)")
    p.add_argument("--out", required=True, help="run directory")
    p.add_argument("--max-minutes", type=int)
    p.add_argument("--probe", action="store_true", help="stop once the join button is reachable")

    p = sub.add_parser("login", help="sign the bot's Google account into its browser profile by hand")
    p.add_argument("--minutes", type=int, default=15)

    for name, help_ in (("transcribe", "RUN_DIR/audio.webm -> transcript.txt"),
                        ("report", "transcript.txt -> report.txt"),
                        ("send", "report.txt -> Telegram (or outbox.txt without --live)"),
                        ("process", "transcribe, report and send")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("run", help="run directory")
        p.add_argument("--date", help="date shown in the report (default from the run directory name)")
        p.add_argument("--live", action="store_true", help="really post to the chat")

    p = sub.add_parser("ask", help="answer a question from all the calls (prints the answer)")
    p.add_argument("question")
    p.add_argument("--asker", default="?", help="who asks (shown to the LLM)")
    p.add_argument("--live-run", help="a run directory to treat as the call in progress")

    p = sub.add_parser("chat", help="the Telegram bot: log the group and answer when addressed (long polling)")
    p.add_argument("--update", help="handle one update from this JSON file instead of polling")
    p.add_argument("--dry-run", action="store_true", help="with --update: print the answer, send nothing")

    p = sub.add_parser("check-chat", help="verify the bot can see the configured Telegram chat")
    p.add_argument("ref", nargs="?", help="chat id, @username or t.me/c/... link (default: config)")

    a = ap.parse_args(argv)
    cfg = config_mod.load(a.config)

    if a.cmd == "run":
        return cmd_run(cfg, a)
    if a.cmd == "record":
        url = a.url or cfg.get("meet_url")
        if not url:
            ap.error("--url or config meet_url is required")
        return record_once(cfg, url, Path(a.out), a.max_minutes or int(cfg["max_minutes"]), probe=a.probe)
    if a.cmd == "login":
        if not cfg.get("google_profile"):
            ap.error("set google_profile in the config first")
        from .recorder import login

        return login(cfg["google_profile"], cfg.get("proxy"), a.minutes)
    if a.cmd == "ask":
        from .assistant import answer

        ans = answer(cfg, a.question, a.asker, "cli", Path(a.live_run).resolve() if a.live_run else None)
        print(ans if ans is not None else "(SKIP: not a question to the bot)")
        return 0
    if a.cmd == "chat":
        from . import chatbot

        return chatbot.run(cfg, a.update, a.dry_run)
    if a.cmd == "check-chat":
        res = telegram.check_chat(cfg, a.ref)
        print(json.dumps(res.get("result") or res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    steps = ("transcribe", "report", "send") if a.cmd == "process" else (a.cmd,)
    process(Path(a.run).resolve(), cfg, a.live, steps, a.date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
