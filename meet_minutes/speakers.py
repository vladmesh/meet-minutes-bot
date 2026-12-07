"""Speaker names for the transcript from Meet's live captions.

While recording, recorder.py logs every caption update into captions.jsonl:
    {"t": <ms since epoch>, "id": <caption block, one per speaker turn>, "name": <display name>, "text": ...}
and bot.json holds audio_started_at (epoch seconds when MediaRecorder started). A caption block is a
time interval with a name; each speech-to-text segment gets the name of the block it overlaps most.
The words still come from speech-to-text: Meet's captions only say who spoke when.
"""
from __future__ import annotations

import json
from pathlib import Path

LEAD = 2.0  # captions appear about 1-2 s after the words are spoken
TAIL = 1.0
SLACK = 3.0  # a segment with no overlapping turn takes the nearest turn this close


def load_turns(run: Path) -> list[tuple[float, float, str]]:
    """(start, end, name) in seconds from the start of audio.webm; [] without captions or a timeline."""
    cc, meta = run / "captions.jsonl", run / "bot.json"
    if not cc.exists() or not meta.exists():
        return []
    started = json.loads(meta.read_text()).get("audio_started_at")
    if not started:
        return []
    blocks: dict = {}
    for raw in cc.read_text().splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        t = float(ev["t"]) / 1000 - float(started)
        b = blocks.setdefault(ev.get("id"), {"first": t, "last": t, "name": ""})
        b["first"], b["last"] = min(b["first"], t), max(b["last"], t)
        if (ev.get("name") or "").strip():
            b["name"] = ev["name"].strip()
    turns = [(b["first"] - LEAD, b["last"] + TAIL, b["name"]) for b in blocks.values() if b["name"]]
    return sorted(turns)


def speaker_for(start: float, end: float, turns: list[tuple[float, float, str]]) -> str | None:
    """The name of the turn that overlaps [start, end] most; else the nearest one within SLACK."""
    best, best_overlap, best_gap = None, 0.0, SLACK
    for t0, t1, name in turns:
        overlap = min(end, t1) - max(start, t0)
        if overlap > best_overlap:
            best, best_overlap = name, overlap
        elif best_overlap <= 0:
            gap = max(t0 - end, start - t1)
            if gap <= best_gap:
                best, best_gap = name, gap
    return best


def label(segments: list[tuple[float, float, str]], turns: list[tuple[float, float, str]]
          ) -> list[tuple[float, str | None, str]]:
    """(start, speaker or None, text) for every (start, end, text) segment."""
    return [(s, speaker_for(s, e, turns) if turns else None, text) for s, e, text in segments]
