"""Post the report to a Telegram chat through the Bot API (token in TELEGRAM_BOT_TOKEN)."""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import secret
from .speakers import short_name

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


HEADING_MAX = 40


def to_html(text: str, participants: list[str] | None = None) -> str:
    """Report text -> Telegram HTML: everything escaped; the title (first line), participants'
    names and short headings ("Выполнено:", "Планы:") in bold."""
    names = {n.lower() for p in participants or [] for n in (p, short_name(p))}
    out = []
    for i, line in enumerate(text.splitlines()):
        bare = line.strip()
        key = bare.rstrip(":").strip().lower()
        heading = bare.endswith(":") and len(bare) <= HEADING_MAX and not bare[:1].isdigit()
        if bare and (i == 0 or key in names or heading):
            out.append(f"<b>{html.escape(bare, quote=False)}</b>")
        else:
            out.append(html.escape(line, quote=False))
    return "\n".join(out)


def bot_api(method: str, payload: dict, token: str | None = None, timeout: int = 60) -> dict:
    url = f"https://api.telegram.org/bot{token or secret('TELEGRAM_BOT_TOKEN')}/{method}"
    data = urllib.parse.urlencode(payload).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=timeout) as r:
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
    mode = cfg.get("telegram_parse_mode")
    sent = []
    # HTML escaping makes a part longer: leave room under Telegram's 4096.
    for part in chunks(report, LIMIT if mode != "HTML" else 3500):
        payload = {"chat_id": chat, "text": part, "disable_web_page_preview": "true"}
        res = {}
        if mode == "HTML":
            res = bot_api("sendMessage", dict(payload, text=to_html(part, cfg.get("participants")),
                                              parse_mode="HTML"))
            if not res.get("ok") and "parse" in str(res.get("description", "")).lower():
                print(f"HTML rejected ({res.get('description')}), sending plain text", flush=True)
                res = {}
        if not res:
            res = bot_api("sendMessage", payload)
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
