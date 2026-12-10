import json
import sys
from pathlib import Path

from meet_minutes import assistant

WORDS = ["ботик", "ботек", "бодик", "бутик", "бот", "bot", "botik"]


def cfg_for(tmp_path: Path, **assist) -> dict:
    return {"_path": str(tmp_path / "config.json"), "runs_dir": str(tmp_path / "runs"), "timezone": "UTC",
            "bot_name": "Ботик", "meeting_title": "Мастермайнд", "participants": ["Влад", "Никита Титов"],
            "speaker_aliases": {"Vladislav": "Влад"}, "language": "ru",
            "llm": {"backend": "command", "command": ["false"]},
            "assistant": {"enabled": True, "wake_words": WORDS, **assist}}


def test_wake_words_match_recognition_variants_only():
    for text in ("Ботик, что обещал Никита?", "бодик скажи", "ботику вопрос", "Бутик, а когда", "Bot, what",
                 "ботек, привет"):
        assert assistant.wake_spans(text, WORDS), text
    for text in ("купил ботинки", "работа идёт", "роботы", "обо всём", "bottle"):
        assert not assistant.wake_spans(text, WORDS), text
    assert assistant.wake_words({"bot_name": "Meeting recorder", "assistant": {}}) == ["meeting", "recorder"]


def caption(t, bid, text, name="Nikita Titov"):
    return {"t": t * 1000, "id": bid, "name": name, "text": text}


def test_tracker_waits_for_the_end_of_the_request():
    tr = assistant.WakeTracker(WORDS, settle=2.5)
    tr.feed(caption(100, 1, "Ботик"))
    tr.feed(caption(100.5, 1, "Ботик, что Влад"))
    assert tr.ready(101) == []  # still speaking
    tr.feed(caption(101.5, 1, "Ботик, что Влад обещал на прошлой неделе"))
    assert tr.ready(102) == []
    assert tr.ready(104.5) == [("Nikita Titov", "Ботик, что Влад обещал на прошлой неделе")]
    assert tr.ready(110) == []  # handled once


def test_tracker_question_mark_ends_the_request_early_and_bare_mentions_are_dropped():
    tr = assistant.WakeTracker(WORDS, settle=2.5)
    tr.feed(caption(10, 3, "Бодик, когда был прошлый созвон? А ещё мы тут"))
    assert tr.ready(10.2) == [("Nikita Titov", "Бодик, когда был прошлый созвон?")]
    # Real captions of 10.12.2026: a mention, not a request; the LLM answers SKIP to it.
    tr.feed(caption(20, 4, "Можешь не писать, ботик ботик пишет. Он скинул все", name="Vladislav Meshkorudnyi"))
    assert tr.ready(30) == [("Vladislav Meshkorudnyi", "ботик пишет. Он скинул все")]
    tr.feed(caption(40, 5, "ботик"))
    assert tr.ready(50) == []  # nothing after the wake word


def test_tracker_two_requests_in_one_block_and_another_speaker_closes_it():
    tr = assistant.WakeTracker(WORDS, settle=5)
    tr.feed(caption(0, 1, "Ботик, кто сегодня первый. И ботик, сколько длился созвон"))
    out = tr.ready(1)
    assert out == [("Nikita Titov", "Ботик, кто сегодня первый. И")]
    tr.feed(caption(2, 2, "Я думаю", name="Vladislav Meshkorudnyi"))
    assert tr.ready(2.1) == [("Nikita Titov", "ботик, сколько длился созвон")]


def test_tracker_new_recorder_attempt_restarts_block_ids():
    tr = assistant.WakeTracker(WORDS, settle=1)
    tr.feed(caption(0, 7, "Ботик, первый вопрос тут"))
    assert len(tr.ready(5)) == 1
    tr.feed(caption(200, 1, "Ботик, второй вопрос тут"))
    assert tr.ready(205) == [("Nikita Titov", "Ботик, второй вопрос тут")]


def make_runs(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    old, new, empty, live = (runs / "2026-11-26", runs / "2026-12-03", runs / "2026-12-05", runs / "2026-12-10")
    for d in (old, new, empty, live, runs / "probe"):
        d.mkdir(parents=True)
    (old / "report.txt").write_text("Влад: обещал купить спальник")
    (old / "transcript.txt").write_text("[0:01:00] Влад: старая расшифровка " + "x" * 3000)
    (new / "report.txt").write_text("Никита: выучил стих")
    (new / "transcript.txt").write_text("[0:02:00] Никита Титов: новая расшифровка")
    (empty / "report.txt").write_text("EMPTY_MEETING")
    (runs / "probe" / "report.txt").write_text("not a dated run")
    t0 = 1796918400000  # 2026-12-10 16:00 UTC
    (live / "captions.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in [
        {"t": t0, "id": 1, "name": "Vladislav Meshkorudnyi", "text": "раз"},
        {"t": t0 + 500, "id": 1, "name": "Vladislav Meshkorudnyi", "text": "раз два три"},
        {"t": t0 + 9000, "id": 2, "name": "Nikita Titov", "text": "я сходил на хайк"},
    ]) + "\nnot json\n")
    (tmp_path / "extra.md").write_text("12.11.2026 Планы: Амир сходить в баню")
    return live


def test_context_has_every_source_with_dates(tmp_path):
    live = make_runs(tmp_path)
    cfg = cfg_for(tmp_path, extra_files=["extra.md", "missing.md"])
    ctx = assistant.build_context(cfg)
    for part in ("File extra.md", "Амир сходить в баню", "Call 26.11.2026: report", "обещал купить спальник",
                 "Call 03.12.2026: transcript", "новая расшифровка", "Call 10.12.2026: live captions",
                 "[16:00] Влад: раз два три", "[16:00] Никита Титов: я сходил на хайк"):
        assert part in ctx, part
    assert "EMPTY_MEETING" not in ctx and "not a dated run" not in ctx
    assert ctx.index("26.11.2026") < ctx.index("03.12.2026") < ctx.index("10.12.2026")
    live_ctx = assistant.build_context(cfg, live_run=live)
    assert "IN PROGRESS NOW" in live_ctx and "live captions (no transcript yet)" not in live_ctx


def test_context_has_the_glossary(tmp_path):
    cfg = cfg_for(tmp_path)
    cfg["glossary"] = ["сайт Хасана -> сайд-хассл"]
    ctx = assistant.build_context(cfg)
    assert ctx.startswith("### Glossary") and "сайт Хасана -> сайд-хассл" in ctx


def test_context_budget_keeps_reports_and_drops_old_transcripts_first(tmp_path):
    make_runs(tmp_path)
    ctx = assistant.build_context(cfg_for(tmp_path, context_chars=1500))
    assert "обещал купить спальник" in ctx and "выучил стих" in ctx  # reports always
    assert "новая расшифровка" in ctx  # the newest transcript fits
    assert "старая расшифровка" not in ctx  # the old one does not


def test_history_tail_in_context(tmp_path):
    cfg = cfg_for(tmp_path, history_file="state/h.jsonl", history_chars=80)
    (tmp_path / "state").mkdir()
    (tmp_path / "state/h.jsonl").write_text("\n".join(json.dumps(
        {"date": 1796918400 + i, "from": "Влад", "text": f"сообщение {i}"}, ensure_ascii=False) for i in range(10)))
    ctx = assistant.build_context(cfg)
    assert "Telegram group chat" in ctx and "сообщение 9" in ctx and "сообщение 0" not in ctx


def test_prompt_and_answer_through_a_command_backend(tmp_path):
    make_runs(tmp_path)
    fake = tmp_path / "llm.py"
    fake.write_text("import sys\np = sys.stdin.read()\n"
                    "print('SKIP' if 'пишет' in p.split('ответить')[-1] else 'Спальник (созвон 26.11.2026).')\n")
    cfg = cfg_for(tmp_path)
    cfg["llm"] = {"backend": "command", "command": [sys.executable, str(fake)]}
    prompt = assistant.build_prompt(cfg, "Ботик, что обещал Влад?", "Никита Титов", "meet")
    assert "Ботик, что обещал Влад?" in prompt and "чат Google Meet" in prompt and "SKIP" in prompt
    assert "обещал купить спальник" in prompt
    assert assistant.answer(cfg, "Ботик, что обещал Влад?", "Никита", "group") == "Спальник (созвон 26.11.2026)."
    assert assistant.answer(cfg, "ботик пишет", "Влад", "meet") is None


def test_meet_assistant_answers_in_background(tmp_path):
    asked = []

    def fake_answer(cfg, question, asker, where, live_run=None):
        asked.append((question, asker, where, live_run))
        return None if "пишет" in question else "Ответ (созвон 03.12.2026)."

    now = [100.0]
    ma = assistant.MeetAssistant(cfg_for(tmp_path), tmp_path, answer_fn=fake_answer, clock=lambda: now[0])
    ma.on_caption(caption(100, 1, "Ботик, что обещал Никита?", name="Vladislav Meshkorudnyi"))
    got = ma.poll()
    ma.worker.join(5)
    assert got + ma.poll() == ["Ответ (созвон 03.12.2026)."]
    assert asked == [("Ботик, что обещал Никита?", "Влад", "meet", tmp_path)]
    ma.on_caption(caption(101, 2, "ботик всё пишет сам"))
    now[0] = 110
    ma.poll()
    ma.worker.join(5)
    assert ma.poll() == []
    log = [json.loads(x) for x in (tmp_path / "assistant.jsonl").read_text().splitlines()]
    assert [r["answer"] for r in log] == ["Ответ (созвон 03.12.2026).", None]


def test_split_message():
    text = "Первое предложение. " * 40
    parts = assistant.split_message(text, 500)
    assert all(len(p) <= 500 for p in parts) and len(parts) == 2
    assert " ".join(parts) == text.strip()
    assert assistant.split_message("коротко", 500) == ["коротко"]
