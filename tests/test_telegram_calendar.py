import json

from meet_minutes import config, gcal, telegram


def test_chat_id_from_link_and_id():
    assert telegram.chat_id_from({"telegram_chat_link": "https://t.me/c/1234567890/42"}) == -1001234567890
    assert telegram.chat_id_from({"telegram_chat_id": "-1009"}) == -1009
    assert telegram.chat_id_from({"telegram_chat_id": "@somegroup"}) == "@somegroup"
    assert telegram.chat_id_from({}) is None


def test_chunks_respect_limit_and_keep_text():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    parts = telegram.chunks(text, 1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts) == text
    assert telegram.chunks("y" * 2500, 1000) == ["y" * 1000, "y" * 1000, "y" * 500]


def test_send_without_live_writes_outbox(tmp_path):
    (tmp_path / "report.txt").write_text("Weekly sync 16.01\n\nAlice\nDone: shipped v2\n")
    assert telegram.send(tmp_path, {"telegram_chat_id": -100123}, live=False) is False
    assert "shipped v2" in (tmp_path / "outbox.txt").read_text()


EVENTS = [
    {"summary": "Weekly sync", "status": "cancelled", "hangoutLink": "https://meet.google.com/aaa-aaaa-aaa"},
    {"summary": "Weekly sync (other group)", "attendees": [{"email": "other@example.org"}],
     "hangoutLink": "https://meet.google.com/bbb-bbbb-bbb"},
    {"summary": "weekly SYNC", "attendees": [{"email": "Alice@Example.com"}],
     "description": "Join: https://meet.google.com/ccc-cccc-ccc"},
]


def test_pick_event_filters_cancelled_and_guests():
    ev = gcal.pick_event(EVENTS, "Weekly sync", ["alice@example.com"])
    assert ev is EVENTS[2]
    assert gcal.pick_event(EVENTS, "Weekly sync") is EVENTS[1]
    assert gcal.pick_event(EVENTS, "Standup") is None


def test_meet_link_sources():
    assert gcal.meet_link(EVENTS[1]) == "https://meet.google.com/bbb-bbbb-bbb"
    assert gcal.meet_link(EVENTS[2]) == "https://meet.google.com/ccc-cccc-ccc"
    video = {"conferenceData": {"entryPoints": [
        {"entryPointType": "phone", "uri": "tel:+100"},
        {"entryPointType": "video", "uri": "https://meet.google.com/ddd-dddd-ddd"}]}}
    assert gcal.meet_link(video) == "https://meet.google.com/ddd-dddd-ddd"
    assert gcal.meet_link({}, "https://meet.google.com/eee-eeee-eee") == "https://meet.google.com/eee-eeee-eee"


def test_config_merges_nested_and_resolves_paths(tmp_path, monkeypatch):
    monkeypatch.delenv("STT_API_KEY", raising=False)
    (tmp_path / "config.json").write_text(json.dumps({
        "llm": {"model": "some-model"}, "google_profile": "state/profile", "participants": ["Alice"]}))
    (tmp_path / ".env").write_text("# comment\nSTT_API_KEY='abc'\n")
    c = config.load(str(tmp_path / "config.json"))
    assert c["llm"] == {"backend": "openai", "base_url": "https://api.openai.com/v1", "model": "some-model"}
    assert c["google_profile"] == str(tmp_path.resolve() / "state/profile")
    assert config.secret("STT_API_KEY") == "abc"
