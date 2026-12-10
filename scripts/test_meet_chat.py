"""Live check of the in-call assistant on a test meeting, without anyone speaking.

The recorder joins URL with the config's bot profile (as `meet-minutes record`), and after JOIN_DELAY seconds
in the call the assistant gets one synthetic caption block "<QUESTION>" from "<SPEAKER>", as if Meet had
captioned it. The rest is real: the request detection, the answer from all runs through the configured LLM,
and the message in the Meet chat. After the post the script screenshots the page into RUN/chat-posted.png and
checks the page shows the text. Use a test config ("live": false, a test meet_url): nothing goes to Telegram.

    MEET_MINUTES_CONFIG=config.test.json xvfb-run -a python scripts/test_meet_chat.py URL RUN \\
        "Ботик, что Амир планировал на 12.11?" [SPEAKER] [MINUTES]
"""
import sys
import time
from pathlib import Path

from meet_minutes import config, recorder
from meet_minutes.assistant import MeetAssistant

JOIN_DELAY = 20


def main() -> int:
    url, run, question = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    speaker = sys.argv[4] if len(sys.argv) > 4 else "Vladislav Meshkorudnyi"
    minutes = int(sys.argv[5]) if len(sys.argv) > 5 else 3
    cfg = config.load()
    if cfg.get("live") or cfg.get("on_finish_command"):
        print("refusing: use a test config with live=false and no on_finish_command")
        return 2
    cfg["assistant"] = dict(cfg.get("assistant") or {}, enabled=True, meet_chat=True)
    run.mkdir(parents=True, exist_ok=True)
    assistant = MeetAssistant(cfg, run)
    started = time.time()
    injected = []
    poll = assistant.poll

    def poll_with_injection():
        if not injected and time.time() - started > JOIN_DELAY:
            t = time.time() * 1000
            assistant.on_caption({"t": t, "id": 9999, "name": speaker, "text": question})
            injected.append(t)
            print(time.strftime("%H:%M:%S"), "injected caption:", question, flush=True)
        return poll()

    assistant.poll = poll_with_injection
    posted = []
    send = recorder.send_chat

    def send_and_check(page, text):
        ok = send(page, text)
        time.sleep(2)
        page.screenshot(path=str(run / "chat-posted.png"))
        shown = text[:60] in page.inner_text("body")
        posted.append((ok, shown, text))
        print(time.strftime("%H:%M:%S"), f"posted={ok} shown_in_page={shown}: {text}", flush=True)
        return ok

    recorder.send_chat = send_and_check
    rc = recorder.record(url, run, name=cfg["bot_name"], profile=cfg.get("google_profile"), proxy=cfg.get("proxy"),
                         admit_timeout=300, max_minutes=minutes, captions=True,
                         admit_guests=bool(cfg.get("admit_guests")),
                         captions_language=cfg.get("captions_language") or cfg.get("language"), assistant=assistant)
    print("recorder rc", rc, "posted", posted, flush=True)
    return 0 if posted and all(ok and shown for ok, shown, _ in posted) else 1


if __name__ == "__main__":
    sys.exit(main())
