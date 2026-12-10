"""Answers to questions about the group's calls, in the Meet chat during a call and in Telegram.

The context is everything the bot has: report.txt and transcript.txt of every dated run (when a run has no
transcript yet, its live captions), optional extra files from the config, the live captions of the call in
progress and the tail of the Telegram group history logged by chatbot.py. Reports always go in; transcripts go
in newest first while they fit into assistant.context_chars. The LLM answers briefly with the date of the call
every fact comes from, says when the records do not have the answer, and replies SKIP when the bot was only
mentioned, not asked.

During a call the recorder feeds every caption update to MeetAssistant: a caption block with a wake word
("Ботик, ..."; speech recognition misspells it, so assistant.wake_words lists the variants) becomes a question
once the speaker finishes the sentence, the answer is computed in a background thread and the recorder posts
it as text in the Meet chat. The bot never speaks.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo

from . import glossary, report, speakers
from .config import resolve

SKIP = "SKIP"
WHERE = {
    "ru": {"meet": "голосом во время созвона (ответ уйдёт текстом в чат Google Meet)",
           "group": "в Telegram-чате группы", "private": "в личном сообщении в Telegram", "cli": "из консоли"},
    "en": {"meet": "by voice during the call (the answer goes as text to the Google Meet chat)",
           "group": "in the group's Telegram chat", "private": "in a private Telegram message",
           "cli": "from the console"},
}
NOW_LABEL = {"ru": "сегодняшний созвон", "en": "today's call"}


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def settings(cfg: dict) -> dict:
    return cfg.get("assistant") or {}


def lang(cfg: dict) -> str:
    return cfg.get("report_language") or cfg.get("language") or "en"


def tz(cfg: dict) -> ZoneInfo:
    return ZoneInfo(cfg.get("timezone") or "UTC")


# --- wake words -------------------------------------------------------------------------------------------

def wake_words(cfg: dict) -> list[str]:
    words = settings(cfg).get("wake_words") or re.findall(r"\w+", cfg.get("bot_name") or "")
    return [w.lower() for w in words if len(w) >= 3]


def is_wake(token: str, words: list[str]) -> bool:
    """A word addresses the bot: equal to a wake word, or a wake word of 4+ letters plus up to 2 letters
    of an ending ("ботику" for "ботик"; "бот" only as itself, so "ботинки" and "работа" do not match)."""
    t = token.lower()
    return any(t == w or (len(w) >= 4 and t.startswith(w) and len(t) - len(w) <= 2) for w in words)


def wake_spans(text: str, words: list[str]) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in re.finditer(r"\w+", text) if is_wake(m.group(), words)]


def n_words(text: str) -> int:
    return len(re.findall(r"\w+", text))


class WakeTracker:
    """Turns Meet caption updates into requests to the bot.

    Captions arrive as growing blocks ({t, id, name, text}, one block per speaker turn). A wake word in a
    block starts a request; it ends at the next wake word in the block, at the first "?" after it, when the
    block has not changed for `settle` seconds, when another block started after it, or `max_wait`
    seconds after the wake word was seen. Requests with fewer than `min_words` words after the wake word
    are dropped (a bare mention). Every wake word is handled once.
    """

    def __init__(self, words: list[str], settle: float = 2.5, max_wait: float = 25.0, min_words: int = 2):
        self.words, self.settle, self.max_wait, self.min_words = words, settle, max_wait, min_words
        self.blocks: dict[tuple[int, int], dict] = {}
        self.epoch, self.max_id, self.last_t = 0, 0, 0.0

    def feed(self, ev: dict) -> None:
        t, bid = float(ev.get("t") or 0) / 1000, int(ev.get("id") or 0)
        # A new recorder attempt in the same run numbers its blocks from 1 again.
        if bid < self.max_id and t - self.last_t > 60:
            self.epoch, self.max_id = self.epoch + 1, 0
        self.max_id, self.last_t = max(self.max_id, bid), max(self.last_t, t)
        b = self.blocks.setdefault((self.epoch, bid), {"name": "", "text": "", "first": t, "last": t,
                                                       "handled": 0, "seen": None})
        if (ev.get("name") or "").strip():
            b["name"] = ev["name"].strip()
        if ev.get("text") != b["text"]:
            b["text"], b["last"] = ev.get("text") or "", t

    def ready(self, now: float) -> list[tuple[str, str]]:
        """(speaker display name, request text from the wake word on) of every request complete by `now`."""
        out = []
        newest = max((b["first"] for b in self.blocks.values()), default=0.0)
        for b in self.blocks.values():
            spans = wake_spans(b["text"], self.words)
            while b["handled"] < len(spans):
                start = spans[b["handled"]][0]
                b["seen"] = b["seen"] or now
                if b["handled"] + 1 < len(spans):
                    tail, done = b["text"][start:spans[b["handled"] + 1][0]], True
                else:
                    tail = b["text"][start:]
                    done = now - b["last"] >= self.settle or newest > b["last"] or now - b["seen"] >= self.max_wait
                    q = tail.find("?")
                    if not done and q > 0 and n_words(tail[:q]) - 1 >= self.min_words:
                        tail, done = tail[:q + 1], True
                if not done:
                    break
                b["handled"] += 1
                b["seen"] = None
                tail = tail.strip()
                if n_words(tail) - 1 >= self.min_words:
                    out.append((b["name"], tail[:500]))
        for key in [k for k, b in self.blocks.items() if now - b["last"] > 900]:
            del self.blocks[key]
        return out


# --- context ----------------------------------------------------------------------------------------------

@dataclass
class Source:
    order: str  # sort key of the output: date, then kind
    title: str
    text: str
    must: bool  # always included (reports, extra files, the call in progress)


def run_date(name: str) -> str | None:
    """'10.12.2026' for a run directory named 2026-12-10[...], None for other names."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", name)
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else None


def caption_lines(run: Path, cfg: dict) -> list[str]:
    """The call as Meet's live captions saw it: "[18:05] Name: text", one line per caption block."""
    path = run / "captions.jsonl"
    if not path.exists():
        return []
    blocks: dict[tuple[int, int], list] = {}
    epoch, max_id, last_t = 0, 0, 0.0
    for raw in path.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(raw)
            t, bid = float(ev["t"]) / 1000, int(ev["id"])
        except (ValueError, KeyError, TypeError):
            continue
        if bid < max_id and t - last_t > 60:
            epoch, max_id = epoch + 1, 0
        max_id, last_t = max(max_id, bid), max(last_t, t)
        b = blocks.setdefault((epoch, bid), [t, "", ""])
        if (ev.get("name") or "").strip():
            b[1] = ev["name"].strip()
        b[2] = ev.get("text") or b[2]
    zone, names, aliases = tz(cfg), cfg.get("participants"), cfg.get("speaker_aliases")
    out = []
    for t, name, text in sorted(blocks.values()):
        if not text.strip():
            continue
        who = speakers.participant_name(name, names, aliases) if name else ""
        stamp = dt.datetime.fromtimestamp(t, zone).strftime("%H:%M")
        out.append(f"[{stamp}] {who}: {text}" if who else f"[{stamp}] {text}")
    return out


def history_lines(cfg: dict, max_chars: int) -> list[str]:
    """The tail of the Telegram group history (chatbot.py) that fits into max_chars."""
    path = resolve(cfg, settings(cfg).get("history_file") or "state/chat-history.jsonl")
    if not path.exists() or max_chars <= 0:
        return []
    zone, lines, size = tz(cfg), [], 0
    for raw in reversed(path.read_text(errors="replace").splitlines()):
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        stamp = dt.datetime.fromtimestamp(float(ev.get("date") or 0), zone).strftime("%d.%m.%Y %H:%M")
        line = f"[{stamp}] {ev.get('from') or '?'}: {ev.get('text') or ''}"
        if size + len(line) > max_chars:
            break
        lines.append(line)
        size += len(line) + 1
    return lines[::-1]


def sources(cfg: dict, live_run: Path | None = None) -> list[Source]:
    a = settings(cfg)
    out = []
    for name in a.get("extra_files") or []:
        p = resolve(cfg, name)
        if p.is_file():
            out.append(Source("0", f"File {p.name}", p.read_text(errors="replace").strip(), True))
    runs = Path(cfg.get("runs_dir") or "runs")
    live = live_run.resolve() if live_run else None
    for run in sorted(p for p in runs.iterdir() if p.is_dir()) if runs.is_dir() else []:
        date = run_date(run.name)
        if not date or run.resolve() == live:
            continue
        key = run.name[:10]
        rep, tr = run / "report.txt", run / "transcript.txt"
        if rep.exists() and not rep.read_text().strip().startswith("EMPTY_MEETING"):
            out.append(Source(key + "1", f"Call {date}: report", rep.read_text(errors="replace").strip(), True))
        if tr.exists():
            out.append(Source(key + "2", f"Call {date}: transcript (speech to text)",
                              tr.read_text(errors="replace").strip(), False))
        elif (cc := caption_lines(run, cfg)):
            out.append(Source(key + "2", f"Call {date}: live captions (no transcript yet)", "\n".join(cc), False))
    if live is not None:
        date = run_date(live.name) or time.strftime("%d.%m.%Y")
        text = "\n".join(caption_lines(live, cfg)) or "(nothing said yet)"
        out.append(Source("9", f"Call {date}: IN PROGRESS NOW ({NOW_LABEL.get(lang(cfg), NOW_LABEL['en'])}), "
                               "live captions so far", text, True))
    return [s for s in out if s.text]


def build_context(cfg: dict, live_run: Path | None = None) -> str:
    """The records for the prompt: required sources whole, then transcripts newest first within the budget."""
    a = settings(cfg)
    srcs = sources(cfg, live_run)
    left = int(a.get("context_chars") or 400000) - sum(len(s.text) for s in srcs if s.must)
    chosen = [s for s in srcs if s.must]
    for s in sorted((s for s in srcs if not s.must), key=lambda s: s.order, reverse=True):
        if len(s.text) <= left:
            chosen.append(s)
            left -= len(s.text)
        elif left > 5000:
            chosen.append(Source(s.order, s.title + " (end cut off)", s.text[:left], False))
            left = 0
    parts = [f"### {s.title}\n{s.text}" for s in sorted(chosen, key=lambda s: s.order)]
    words = glossary.report_section(cfg)
    if words:
        parts.insert(0, "### " + words)
    hist = history_lines(cfg, int(a.get("history_chars") or 0))
    if hist:
        parts.append("### Telegram group chat (latest messages)\n" + "\n".join(hist))
    return "\n\n".join(parts) if parts else "(no records yet)"


def prompt_template(cfg: dict) -> str:
    custom = settings(cfg).get("prompt_file")
    if custom:
        return resolve(cfg, custom).read_text()
    files = resources.files("meet_minutes").joinpath("prompts")
    name = f"assistant.{lang(cfg)}.txt"
    return files.joinpath(name if files.joinpath(name).is_file() else "assistant.en.txt").read_text()


def build_prompt(cfg: dict, question: str, asker: str, where: str, live_run: Path | None = None,
                 now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(tz(cfg))
    places = WHERE.get(lang(cfg), WHERE["en"])
    return prompt_template(cfg).replace("\\\n", "").format(
        bot_name=cfg.get("bot_name") or "bot", title=cfg.get("meeting_title") or "",
        participants=", ".join(cfg.get("participants") or []) or "-",
        where=places.get(where, where), today=now.strftime("%d.%m.%Y"), asker=asker or "?",
        max_chars=int(settings(cfg).get("max_answer_chars") or 500),
        context=build_context(cfg, live_run), question=question.strip())


def answer(cfg: dict, question: str, asker: str, where: str, live_run: Path | None = None) -> str | None:
    """The bot's answer, or None when the LLM says the bot was not really asked (SKIP)."""
    a = settings(cfg)
    prompt = build_prompt(cfg, question, asker, where, live_run)
    runs = Path(cfg.get("runs_dir") or "runs")
    out = report.complete(cfg, prompt, cwd=runs if runs.is_dir() else None, llm=a.get("llm"),
                          timeout=int(a.get("llm_timeout") or 300)).strip()
    if not out or out.strip(" .*`\"'").upper() == SKIP:
        return None
    return out


# --- during the call --------------------------------------------------------------------------------------

class MeetAssistant:
    """Captions in (on_caption, from the recorder's caption callback), answers out (poll, from its main loop).

    Both run on the recorder's thread; the LLM call runs in a worker thread, one request at a time. Every
    request and answer is logged into RUN/assistant.jsonl."""

    def __init__(self, cfg: dict, run: Path, answer_fn=None, clock=time.time):
        self.cfg, self.run, self.clock = cfg, run, clock
        self.answer_fn = answer_fn or answer
        self.tracker = WakeTracker(wake_words(cfg))
        self.queue: list[tuple[str, str]] = []
        self.outbox: list[str] = []
        self.lock = threading.Lock()
        self.worker: threading.Thread | None = None

    def on_caption(self, ev: dict) -> None:
        self.tracker.feed(ev)

    def _log(self, **rec) -> None:
        try:
            with open(self.run / "assistant.jsonl", "a") as f:
                f.write(json.dumps(dict(rec, at=time.time()), ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _work(self, name: str, text: str) -> None:
        who = speakers.participant_name(name, self.cfg.get("participants"), self.cfg.get("speaker_aliases")) \
            if name else "?"
        t0 = time.time()
        try:
            ans = self.answer_fn(self.cfg, text, who, "meet", self.run)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            log(f"assistant: answer failed: {e}")
            self._log(asker=who, question=text, error=str(e)[:300])
            return
        self._log(asker=who, question=text, answer=ans, seconds=round(time.time() - t0, 1))
        log(f"assistant: {who}: {text[:80]!r} -> {'skip' if ans is None else 'answer'}")
        if ans:
            with self.lock:
                self.outbox.append(ans)

    def poll(self) -> list[str]:
        """Start the work on complete requests; the answers ready to post since the last call."""
        self.queue.extend(self.tracker.ready(self.clock()))
        if self.queue and not (self.worker and self.worker.is_alive()):
            name, text = self.queue.pop(0)
            self.worker = threading.Thread(target=self._work, args=(name, text), daemon=True)
            self.worker.start()
        with self.lock:
            out, self.outbox = self.outbox, []
        return out


def split_message(text: str, limit: int = 500) -> list[str]:
    """Pieces of at most `limit` characters, cut at a sentence or word boundary where possible."""
    out, text = [], text.strip()
    while len(text) > limit:
        cut = max(text.rfind(". ", 0, limit), text.rfind("\n", 0, limit))
        cut = cut + 1 if cut > limit // 2 else (text.rfind(" ", 0, limit) if text.rfind(" ", 0, limit) > 0 else limit)
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    return out + ([text] if text else [])
