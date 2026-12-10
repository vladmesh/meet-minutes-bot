"""Speaker names for the transcript from Meet's live captions.

While recording, recorder.py logs every caption update into captions.jsonl:
    {"t": <ms since epoch>, "id": <caption block, one per speaker turn>, "name": <display name>, "text": ...}
and bot.json holds audio_started_at (epoch seconds when MediaRecorder started). A caption block is a
time interval with a name; each speech-to-text segment gets the name of the block it overlaps most.
The words still come from speech-to-text: Meet's captions only say who spoke when.

Meet shows display names ("Sasha P.", "Maria Ivanova"); participant_name() maps them to the names
from the config's "participants" ("Саша", "Мария Иванова") by explicit "speaker_aliases" or by
matching name words across Cyrillic and Latin spellings.
"""
from __future__ import annotations

import json
import re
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


_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s",
                 "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"], strict=True))
# Latin spellings of the same sound that transliterations disagree on.
_FOLD = (("shch", "sch"), ("kh", "h"), ("ts", "c"), ("yu", "u"), ("ya", "a"), ("zh", "j"),
         ("iy", "i"), ("y", "i"), ("w", "v"), ("x", "ks"))


def _words(name: str) -> list[str]:
    """Lower-case Latin words of a name: Cyrillic transliterated, spelling variants folded."""
    out = []
    for w in re.findall(r"\w+", name.lower()):
        w = "".join(_CYR.get(ch, ch) for ch in w)
        for a, b in _FOLD:
            w = w.replace(a, b)
        if len(w) >= 3 and not w.isdigit():
            out.append(w)
    return out


def short_name(participant: str) -> str:
    """The name as written in the report: the config entry without a parenthesised note."""
    return re.sub(r"\s*\(.*?\)", "", participant).strip() or participant


def participant_name(display: str, participants: list[str] | None,
                     aliases: dict[str, str] | None = None) -> str:
    """The participant a Meet display name belongs to, or the display name itself when unsure.

    `aliases` (display-name fragment -> participant) wins; otherwise a participant matches when one of
    their name words and one of the display name's words start the same way (Alex ~ Alexander,
    Мария ~ Maria, Тимурхан ~ Timurkhan). A display name that fits two participants keeps its name.
    """
    low = display.lower()
    for frag, who in (aliases or {}).items():
        if frag and frag.lower() in low:
            return short_name(who)
    words = _words(display)
    hits = []
    for p in participants or []:
        pw = _words(p)
        score = sum(1 for a in pw for b in words if a.startswith(b) or b.startswith(a))
        if score:
            hits.append((score, p))
    hits.sort(reverse=True)
    if hits and (len(hits) == 1 or hits[0][0] > hits[1][0]):
        return short_name(hits[0][1])
    return display


def rename(turns: list[tuple[float, float, str]], participants: list[str] | None,
           aliases: dict[str, str] | None = None) -> list[tuple[float, float, str]]:
    """Caption turns with participants' names instead of Meet display names where they match."""
    cache: dict[str, str] = {}
    return [(a, b, cache.setdefault(n, participant_name(n, participants, aliases))) for a, b, n in turns]
