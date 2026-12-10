"""The bot in the Telegram group: logs the group's messages and answers when it is addressed.

`meet-minutes chat` long-polls getUpdates with the token in the environment variable assistant.token_env and
answers in the chats of assistant.chats (default telegram_chat_id) when a message @mentions the bot, replies
to one of its messages, starts with /ask or contains a wake word ("Ботик, ..."); in a private chat with a user
of assistant.private_users every message is a question. Answers come from assistant.answer() and go back as a
reply. Every message of a served group is appended to assistant.history_file, which becomes part of the
context. The LLM may decide the bot was only mentioned (SKIP), then nothing is sent.

Telegram gives a token's updates to one consumer only: a second getUpdates poller of the same token takes
updates away from the first one and both get 409 Conflict. So the token must belong to this bot alone. The
bot refuses to start when the token equals one in the files of assistant.token_conflicts_with (exit 2), and
stops at the first 409 instead of fighting (exit 3). A bot in privacy mode only sees mentions, replies and
commands in a group: disable privacy mode in @BotFather for the wake word and the history to work.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import assistant, speakers, telegram
from .config import resolve, secret

EXIT_CONFIG, EXIT_CONFLICT = 2, 3
FAILED = {"ru": "Не получилось ответить, попробуйте позже.", "en": "Could not answer, please try again later."}


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def bot_token(cfg: dict) -> str:
    """The chat bot's token; SystemExit(2) when it is missing or another getUpdates consumer polls it."""
    a = assistant.settings(cfg)
    env = a.get("token_env") or "TELEGRAM_BOT_TOKEN"
    token = (secret(env, required=False) or "").strip()
    if not token:
        log(f"chat: {env} is not set (environment or .env next to the config)")
        raise SystemExit(EXIT_CONFIG)
    for name in a.get("token_conflicts_with") or []:
        p = resolve(cfg, name)
        if p.is_file() and p.read_text().strip() == token:
            log(f"chat: refusing to poll: the token in {env} is the one in {p}, which another program polls")
            raise SystemExit(EXIT_CONFIG)
    return token


def display_name(user: dict | None) -> str:
    if not user:
        return "?"
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
    return name or user.get("username") or str(user.get("id") or "?")


def message_text(msg: dict) -> str:
    return msg.get("text") or msg.get("caption") or ""


def addressed(msg: dict, me: dict, words: list[str]) -> str | None:
    """The question when `msg` is addressed to the bot `me` (getMe), else None.

    Addressed: an @username mention or a text_mention of the bot, a reply to the bot's message, /ask[@bot],
    or a wake word. The mention and /ask are cut from the question; the replied-to text is quoted after it."""
    text = message_text(msg)
    user = (me.get("username") or "").lower()
    hit = False
    cut: list[tuple[int, int]] = []
    for e in msg.get("entities") or msg.get("caption_entities") or []:
        frag = text[e.get("offset", 0):e.get("offset", 0) + e.get("length", 0)]
        if e.get("type") == "mention" and user and frag.lower() == "@" + user:
            hit = True
            cut.append((e["offset"], e["offset"] + e["length"]))
        elif e.get("type") == "text_mention" and (e.get("user") or {}).get("id") == me.get("id"):
            hit = True
        elif e.get("type") == "bot_command" and e.get("offset") == 0:
            cmd, _, target = frag.lower().partition("@")
            if cmd == "/ask" and (not target or target == user):
                hit = True
                cut.append((0, e["length"]))
    reply = msg.get("reply_to_message") or {}
    if (reply.get("from") or {}).get("id") == me.get("id"):
        hit = True
    if not hit and not assistant.wake_spans(text, words):
        return None
    for a, b in sorted(cut, reverse=True):
        text = text[:a] + text[b:]
    question = re.sub(r"\s+", " ", text).strip(" ,")
    quoted = message_text(reply).strip()
    if quoted:
        question += f"\n(in reply to {display_name(reply.get('from'))}: «{quoted[:1500]}»)"
    return question or None


class ChatBot:
    def __init__(self, cfg: dict, api=None, answer_fn=None, token: str | None = None):
        self.cfg = cfg
        a = assistant.settings(cfg)
        if api is None:
            token = token or bot_token(cfg)

            def api(method, payload, timeout=60):
                return telegram.bot_api(method, payload, token=token, timeout=timeout)
        self.api = api
        self.answer_fn = answer_fn or assistant.answer
        me = self.api("getMe", {})
        if not me.get("ok"):
            raise SystemExit(f"getMe failed: {me}")
        self.me = me["result"]
        chats = a.get("chats") or [telegram.chat_id_from(cfg)]
        self.chats = {int(c) for c in chats if c is not None}
        self.private = {int(u) for u in a.get("private_users") or []}
        self.words = assistant.wake_words(cfg)
        self.history = resolve(cfg, a.get("history_file") or "state/chat-history.jsonl")
        self.state = self.history.with_name("chat-state.json")
        self.lang = assistant.lang(cfg)

    def _record(self, msg: dict, text: str, sender: str) -> None:
        self.history.parent.mkdir(parents=True, exist_ok=True)
        rec = {"date": msg.get("date") or int(time.time()), "chat": msg["chat"]["id"], "id": msg.get("message_id"),
               "from": sender, "text": text}
        if (msg.get("reply_to_message") or {}).get("message_id"):
            rec["reply_to"] = msg["reply_to_message"]["message_id"]
        with open(self.history, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def asker(self, user: dict | None) -> str:
        return speakers.participant_name(display_name(user), self.cfg.get("participants"),
                                         self.cfg.get("speaker_aliases"))

    def handle(self, update: dict, dry: bool = False) -> str | None:
        """Log and maybe answer one update; returns the answer (also when `dry`, which sends nothing)."""
        msg = update.get("message")
        if not isinstance(msg, dict) or not msg.get("chat"):
            return None
        chat = msg["chat"]
        cid = int(chat["id"])
        if msg.get("migrate_to_chat_id") and cid in self.chats:
            self.chats.add(int(msg["migrate_to_chat_id"]))
            log(f"chat: group {cid} became {msg['migrate_to_chat_id']}; set assistant.chats in the config")
            return None
        text = message_text(msg)
        group = cid in self.chats
        private = chat.get("type") == "private" and (msg.get("from") or {}).get("id") in self.private
        if not (group or private) or not text:
            return None
        if group and not dry:
            self._record(msg, text, self.asker(msg.get("from")))
        if private:
            question = None if text.strip().startswith("/start") else text.strip()
        else:
            question = addressed(msg, self.me, self.words)
        if not question:
            return None
        where = "group" if group else "private"
        if not dry:
            self.api("sendChatAction", {"chat_id": cid, "action": "typing"})
        try:
            ans = self.answer_fn(self.cfg, question, self.asker(msg.get("from")), where)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            log(f"chat: answer failed: {e}")
            ans = FAILED.get(self.lang, FAILED["en"])
        log(f"chat: {cid}/{msg.get('message_id')}: {question[:80]!r} -> {'skip' if ans is None else 'answer'}")
        if ans is None or dry:
            return ans
        for part in telegram.chunks(ans):
            res = self.api("sendMessage", {"chat_id": cid, "text": part, "reply_to_message_id": msg["message_id"],
                                           "allow_sending_without_reply": "true",
                                           "disable_web_page_preview": "true"})
            if not res.get("ok"):
                log(f"chat: sendMessage failed: {res}")
                break
            if group:
                self._record(res["result"], part, self.cfg.get("bot_name") or "bot")
        return ans

    def _last(self) -> int:
        try:
            return int(json.loads(self.state.read_text())["last_update_id"])
        except (OSError, ValueError, KeyError):
            return 0

    def _save(self, update_id: int) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"last_update_id": update_id}))

    def run(self, poll_timeout: int = 50) -> int:
        log(f"chat: @{self.me.get('username')} serves chats {sorted(self.chats)}, private {sorted(self.private)}")
        last, offset, delay = self._last(), None, 0
        while True:
            payload = {"timeout": poll_timeout, "allowed_updates": json.dumps(["message"])}
            if offset is not None:
                payload["offset"] = offset
            try:
                res = self.api("getUpdates", payload, timeout=poll_timeout + 15)
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "description": str(e)}
            if not res.get("ok"):
                if res.get("error_code") == 409:
                    log(f"chat: another program polls this token ({res.get('description')}); stopping")
                    return EXIT_CONFLICT
                if res.get("error_code") == 401:
                    log("chat: the token is not valid")
                    return EXIT_CONFIG
                delay = min(60, delay * 2 or 5)
                log(f"chat: getUpdates failed ({res.get('description')}), retry in {delay}s")
                time.sleep(delay)
                continue
            delay = 0
            for upd in res.get("result") or []:
                uid = int(upd["update_id"])
                offset = uid + 1
                if uid <= last:
                    continue  # handled before a restart
                try:
                    self.handle(upd)
                except Exception as e:  # noqa: BLE001
                    log(f"chat: update {uid} failed: {e}")
                last = uid
                self._save(uid)


def run(cfg: dict, update_file: str | None = None, dry: bool = False) -> int:
    """`meet-minutes chat`: poll forever, or handle one update from a JSON file (a synthetic test)."""
    a = assistant.settings(cfg)
    if not a.get("enabled"):
        log("chat: assistant.enabled is false in the config")
        return EXIT_CONFIG
    if update_file:
        upd = json.loads(Path(update_file).read_text())
        if dry:
            # getMe only (never getUpdates or sendMessage), so it is safe on any token.
            token = secret(a.get("token_env") or "TELEGRAM_BOT_TOKEN", required=False)
            me = (telegram.bot_api("getMe", {}, token=token).get("result") if token else None) or {"id": 0}
            bot = ChatBot(cfg, api=lambda m, p, timeout=60: {"ok": True, "result": me if m == "getMe" else {}})
        else:
            bot = ChatBot(cfg)
        ans = bot.handle(upd, dry=dry)
        print(ans if ans is not None else "(no answer)")
        return 0
    return ChatBot(cfg).run()
