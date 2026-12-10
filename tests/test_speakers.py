import json

from meet_minutes import speakers
from meet_minutes.transcribe import clean_spans, transcript_lines


def write_run(tmp_path, events, started=1000.0):
    (tmp_path / "bot.json").write_text(json.dumps({"audio_started_at": started}))
    (tmp_path / "captions.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\nnot json\n")
    return tmp_path


def ev(sec, block, name, text="..."):
    return {"t": int((1000.0 + sec) * 1000), "id": block, "name": name, "text": text}


def test_turns_from_caption_blocks(tmp_path):
    run = write_run(tmp_path, [
        ev(5, 1, "Alice", "hi"), ev(7, 1, "Alice", "hi all"), ev(12, 2, "Bob", "hello"),
        ev(15, 2, "Bob", "hello there"), ev(20, 3, "", "nameless block is skipped"),
    ])
    assert speakers.load_turns(run) == [(3.0, 8.0, "Alice"), (10.0, 16.0, "Bob")]


def test_no_captions_or_no_timeline(tmp_path):
    assert speakers.load_turns(tmp_path) == []
    (tmp_path / "captions.jsonl").write_text(json.dumps(ev(1, 1, "Alice")) + "\n")
    (tmp_path / "bot.json").write_text(json.dumps({"stats": {}}))
    assert speakers.load_turns(tmp_path) == []


def test_speaker_by_overlap_and_nearest():
    turns = [(0.0, 10.0, "Alice"), (9.0, 30.0, "Bob")]
    assert speakers.speaker_for(1.0, 8.0, turns) == "Alice"
    assert speakers.speaker_for(8.0, 20.0, turns) == "Bob"       # overlaps Bob more
    assert speakers.speaker_for(31.5, 33.0, turns) == "Bob"      # 1.5 s after Bob's turn
    assert speakers.speaker_for(60.0, 65.0, turns) is None       # nobody near


def test_transcript_lines_with_and_without_names():
    chunks = [{"segments": [
        {"start": 1.0, "end": 6.0, "text": "I shipped the landing page this week."},
        {"start": 12.0, "end": 18.0, "text": "The demo slipped to Friday, sorry."},
        {"start": 100.0, "end": 104.0, "text": "Somebody nobody captioned said this."},
    ]}]
    segs = clean_spans(chunks, 300)
    turns = [(0.0, 8.0, "Alice"), (10.0, 20.0, "Bob")]
    assert transcript_lines(segs, turns) == [
        "[0:00:01] Alice: I shipped the landing page this week.",
        "[0:00:12] Bob: The demo slipped to Friday, sorry.",
        "[0:01:40] Somebody nobody captioned said this.",
    ]
    assert transcript_lines(segs, [])[0] == "[0:00:01] I shipped the landing page this week."


PEOPLE = ["Саша", "Мария Иванова", "Тимур (Тимурхан)"]


def test_display_names_map_to_participants():
    assert speakers.participant_name("Sasha Petrov", PEOPLE) == "Саша"
    assert speakers.participant_name("Maria Ivanova", PEOPLE) == "Мария Иванова"
    assert speakers.participant_name("Timurkhan K.", PEOPLE) == "Тимур"
    assert speakers.participant_name("Мария", PEOPLE) == "Мария Иванова"
    assert speakers.participant_name("Guest 42", PEOPLE) == "Guest 42"          # unknown: kept
    assert speakers.participant_name("Maria Sasha", PEOPLE) == "Maria Sasha"    # fits two: kept
    assert speakers.participant_name("Ann", []) == "Ann"


def test_aliases_win():
    aliases = {"cool nick": "Тимур (Тимурхан)", "Sasha": "Мария Иванова"}
    assert speakers.participant_name("Cool Nick", PEOPLE, aliases) == "Тимур"
    assert speakers.participant_name("Sasha P.", PEOPLE, aliases) == "Мария Иванова"


def test_synthetic_call_gets_real_names(tmp_path):
    """Captions name the speakers in Latin, speech-to-text has the words: lines carry participants' names."""
    run = write_run(tmp_path, [
        ev(3, "a", "Sasha Petrov", "за неделю"), ev(8, "a", "Sasha Petrov", "за неделю сделал лендинг"),
        ev(12, "b", "Maria Ivanova", "у меня"), ev(19, "b", "Maria Ivanova", "у меня демо в пятницу"),
        ev(24, "c", "Timurkhan", "я"), ev(29, "c", "Timurkhan", "я нашёл двух клиентов"),
    ])
    turns = speakers.rename(speakers.load_turns(run), PEOPLE)
    chunks = [{"segments": [
        {"start": 2.0, "end": 7.5, "text": "За неделю сделал лендинг, запустил рекламу."},
        {"start": 11.0, "end": 18.5, "text": "У меня демо переехало на пятницу."},
        {"start": 23.0, "end": 28.0, "text": "Я нашёл двух клиентов на консультации."},
        {"start": 90.0, "end": 95.0, "text": "Реплика, которую субтитры не поймали."},
    ]}]
    assert transcript_lines(clean_spans(chunks, 300), turns) == [
        "[0:00:02] Саша: За неделю сделал лендинг, запустил рекламу.",
        "[0:00:11] Мария Иванова: У меня демо переехало на пятницу.",
        "[0:00:23] Тимур: Я нашёл двух клиентов на консультации.",
        "[0:01:30] Реплика, которую субтитры не поймали.",
    ]
