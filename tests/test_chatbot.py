import json

import pytest

from meet_minutes import chatbot

GROUP = -5320277539
BOT = {"id": 42, "is_bot": True, "first_name": "Ботик", "username": "botik_test_bot"}
VLAD = {"id": 1, "first_name": "Vladislav", "last_name": "M"}
NIKITA = {"id": 2, "first_name": "Никита"}


def cfg_for(tmp_path, **assist):
    return {"_path": str(tmp_path / "config.json"), "runs_dir": str(tmp_path / "runs"), "bot_name": "Ботик",
            "participants": ["Влад", "Никита Титов"], "speaker_aliases": {"Vladislav": "Влад"}, "language": "ru",
            "telegram_chat_id": GROUP, "timezone": "UTC",
            "assistant": {"enabled": True, "wake_words": ["ботик", "бот"], "private_users": [1],
                          "history_file": "state/history.jsonl", **assist}}


class FakeApi:
    def __init__(self, updates=()):
        self.calls, self.updates, self.next_id = [], list(updates), 100

    def __call__(self, method, payload, timeout=60):
        self.calls.append((method, payload))
        if method == "getMe":
            return {"ok": True, "result": BOT}
        if method == "sendMessage":
            self.next_id += 1
            return {"ok": True, "result": {"message_id": self.next_id, "date": 1796918500, "chat": {"id": GROUP}}}
        if method == "getUpdates":
            return self.updates.pop(0) if self.updates else {"ok": False, "error_code": 409, "description": "Conflict"}
        return {"ok": True, "result": True}

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


def msg(text, user=VLAD, chat=GROUP, mid=10, **extra):
    chat_obj = {"id": chat, "type": "private" if chat > 0 else "group"}
    return {"update_id": mid, "message": {"message_id": mid, "date": 1796918400, "from": user, "chat": chat_obj,
                                          "text": text, **extra}}


def answers(log):
    def fake(cfg, question, asker, where, live_run=None):
        log.append((question, asker, where))
        return None if "пишет" in question else "Обещал спальник (созвон 26.11.2026)."
    return fake


def test_addressed_by_mention_reply_command_and_wake_word():
    words = ["ботик"]
    m = msg("@Botik_Test_Bot что обещал Влад?", entities=[{"type": "mention", "offset": 0, "length": 15}])
    assert chatbot.addressed(m["message"], BOT, words) == "что обещал Влад?"
    m = msg("/ask@botik_test_bot когда созвон", entities=[{"type": "bot_command", "offset": 0, "length": 19}])
    assert chatbot.addressed(m["message"], BOT, words) == "когда созвон"
    m = msg("а подробнее?", reply_to_message={"message_id": 5, "from": BOT, "text": "Спальник (созвон 26.11)."})
    q = chatbot.addressed(m["message"], BOT, words)
    assert q.startswith("а подробнее?") and "Спальник (созвон 26.11)." in q
    assert chatbot.addressed(msg("Ботик, что решили?")["message"], BOT, words) == "Ботик, что решили?"
    m = msg("@someone_else привет", entities=[{"type": "mention", "offset": 0, "length": 13}])
    assert chatbot.addressed(m["message"], BOT, words) is None
    assert chatbot.addressed(msg("обычное сообщение")["message"], BOT, words) is None
    m = msg("/ask@other_bot x", entities=[{"type": "bot_command", "offset": 0, "length": 14}])
    assert chatbot.addressed(m["message"], BOT, words) is None


def test_group_message_is_logged_and_answered_as_a_reply(tmp_path):
    api, log = FakeApi(), []
    bot = chatbot.ChatBot(cfg_for(tmp_path), api=api, answer_fn=answers(log))
    assert bot.handle(msg("просто болтаем", user=NIKITA, mid=9)) is None
    assert bot.handle(msg("Ботик, что обещал Влад?", user=NIKITA)) == "Обещал спальник (созвон 26.11.2026)."
    assert log == [("Ботик, что обещал Влад?", "Никита Титов", "group")]
    (sent,) = api.sent()
    assert sent["chat_id"] == GROUP and sent["reply_to_message_id"] == 10
    assert ("sendChatAction", {"chat_id": GROUP, "action": "typing"}) in api.calls
    hist = [json.loads(x) for x in (tmp_path / "state/history.jsonl").read_text().splitlines()]
    assert [(h["from"], h["text"]) for h in hist] == [
        ("Никита Титов", "просто болтаем"), ("Никита Титов", "Ботик, что обещал Влад?"),
        ("Ботик", "Обещал спальник (созвон 26.11.2026).")]


def test_skip_other_chats_and_strangers_in_private(tmp_path):
    api, log = FakeApi(), []
    bot = chatbot.ChatBot(cfg_for(tmp_path), api=api, answer_fn=answers(log))
    assert bot.handle(msg("ботик всё пишет", user=NIKITA)) is None  # mentioned, not asked: no message
    assert bot.handle(msg("Ботик, вопрос?", chat=-100999)) is None  # a chat it does not serve
    assert bot.handle(msg("что обещал Влад?", user=NIKITA, chat=2)) is None  # private, not allowed
    assert bot.handle(msg("что обещал Влад?", user=VLAD, chat=1)) is not None  # private, allowed: no wake word needed
    assert [q[2] for q in log] == ["group", "private"]
    assert len(api.sent()) == 1 and api.sent()[0]["chat_id"] == 1
    assert len((tmp_path / "state/history.jsonl").read_text().splitlines()) == 1  # only the group message


def test_dry_run_sends_nothing(tmp_path):
    api, log = FakeApi(), []
    bot = chatbot.ChatBot(cfg_for(tmp_path), api=api, answer_fn=answers(log))
    assert bot.handle(msg("Ботик, что обещал Влад?"), dry=True)
    assert api.sent() == [] and not (tmp_path / "state/history.jsonl").exists()


def test_failed_llm_still_replies(tmp_path):
    def boom(*a, **k):
        raise SystemExit("claude failed")
    api = FakeApi()
    bot = chatbot.ChatBot(cfg_for(tmp_path), api=api, answer_fn=boom)
    assert bot.handle(msg("Ботик, что обещал Влад?")) == chatbot.FAILED["ru"]
    assert api.sent()[0]["text"] == chatbot.FAILED["ru"]


def test_poll_loop_skips_handled_updates_and_stops_on_conflict(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state/chat-state.json").write_text(json.dumps({"last_update_id": 10}))
    api, log = FakeApi([{"ok": True, "result": [msg("Ботик, старое?", mid=10), msg("Ботик, новое?", mid=11)]}]), []
    bot = chatbot.ChatBot(cfg_for(tmp_path), api=api, answer_fn=answers(log))
    assert bot.run(poll_timeout=0) == chatbot.EXIT_CONFLICT
    assert [q[0] for q in log] == ["Ботик, новое?"]
    polls = [p for m, p in api.calls if m == "getUpdates"]
    assert "offset" not in polls[0] and polls[1]["offset"] == 12
    assert json.loads((tmp_path / "state/chat-state.json").read_text()) == {"last_update_id": 11}


def test_token_guard_refuses_a_token_another_poller_uses(tmp_path, monkeypatch):
    (tmp_path / "other.token").write_text("123:abc\n")
    cfg = cfg_for(tmp_path, token_env="CHAT_BOT_TOKEN", token_conflicts_with=["other.token"])
    monkeypatch.setenv("CHAT_BOT_TOKEN", "123:abc")
    with pytest.raises(SystemExit) as e:
        chatbot.bot_token(cfg)
    assert e.value.code == chatbot.EXIT_CONFIG
    monkeypatch.setenv("CHAT_BOT_TOKEN", "456:def")
    assert chatbot.bot_token(cfg) == "456:def"
    monkeypatch.delenv("CHAT_BOT_TOKEN")
    with pytest.raises(SystemExit):
        chatbot.bot_token(cfg)
