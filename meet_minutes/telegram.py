"""Post the report to a Telegram chat through the Bot API (token in TELEGRAM_BOT_TOKEN)."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import secret

LIMIT = 4000  # Telegram allows 4096 characters per message


def chat_id_from(cfg: dict) -> int | str | None:
    """telegram_chat_id as given, or derived from a message link https://t.me/c/<id>/<msg>."""
    cid = cfg.get("telegram_chat_id")
    if cid:
        return cid if isinstance(cid, str) and cid.startswith("@") else int(cid)
    m = re.search(r"t\.me/c/(\d+)", cfg.get("telegram_chat_link") or "")
    return int("-100" + m.group(1)) if m else None


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    """Split on line breaks where possible so no message is longer than `limit`."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            out.append(cur)
            cur = ""
        cur += line
    if cur:
        out.append(cur)
    return [c.strip("\n") for c in out if c.strip()]


def bot_api(method: str, payload: dict) -> dict:
    url = f"https://api.telegram.org/bot{secret('TELEGRAM_BOT_TOKEN')}/{method}"
    data = urllib.parse.urlencode(payload).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}") or {"ok": False, "error_code": e.code}


def send(run: Path, cfg: dict, live: bool) -> bool:
    """Send report.txt; without `live` (or a chat id) only write outbox.txt. True when sent."""
    report = (run / "report.txt").read_text().strip()
    if report.startswith("EMPTY_MEETING"):
        print("empty meeting, nothing to send", flush=True)
        return False
    chat = chat_id_from(cfg)
    if not live or chat is None:
        (run / "outbox.txt").write_text(f"to: {chat}\n\n{report}\n")
        print(f"not sent (live={live}, chat={chat}); written to {run / 'outbox.txt'}", flush=True)
        return False
    sent = []
    for part in chunks(report):
        res = bot_api("sendMessage", {"chat_id": chat, "text": part, "disable_web_page_preview": "true"})
        if not res.get("ok"):
            raise SystemExit(f"sendMessage failed: {res}")
        sent.append(res["result"]["message_id"])
    (run / "sent.json").write_text(json.dumps({"chat_id": chat, "message_ids": sent, "at": time.time()}))
    print(f"sent {len(sent)} message(s)", flush=True)
    return True


def check_chat(cfg: dict, ref: str | None = None) -> dict:
    """getChat for the configured chat (or `ref`): the bot must already be a member."""
    chat = ref or chat_id_from(cfg)
    if chat is None:
        raise SystemExit("no telegram_chat_id or telegram_chat_link in the config")
    return bot_api("getChat", {"chat_id": chat})
