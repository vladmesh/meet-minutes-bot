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
