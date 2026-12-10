"""audio.webm -> transcript.txt through any OpenAI-compatible speech-to-text endpoint.

The recording is split into mono 16 kHz Opus pieces with ffmpeg (long silences cut out, each piece
at most chunk_seconds, well under the usual 25 MB upload limit) and every piece is sent to
`<stt_base_url>/audio/transcriptions`.
Speech-to-text has no speaker diarization; when the recorder logged Meet's live captions, every line
gets the speaker's display name from them (see speakers.py), otherwise the line has no name.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from importlib import resources
from pathlib import Path

from . import speakers
from .config import secret


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# Silences at least this long are cut out before speech-to-text: Whisper invents text over long
# silence (the bot joins before the others) and its timestamps drift after it, which would break the
# alignment with the caption timeline. Every piece keeps its real offset in the recording.
SILENCE_DB = -50
SILENCE_SECONDS = 20
PAD = 0.5


def parse_silences(log: str, duration: float) -> list[tuple[float, float]]:
    """(start, end) of every silence in ffmpeg silencedetect output; an open silence runs to `duration`."""
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    return [(max(0.0, a), ends[i] if i < len(ends) else duration) for i, a in enumerate(starts)]


def speech_regions(silences: list[tuple[float, float]], duration: float,
                   chunk_seconds: int) -> list[tuple[float, float]]:
    """The recording minus the long silences, padded a little, cut into pieces of at most chunk_seconds."""
    regions, pos = [], 0.0
    for a, b in sorted(silences):
        if a > pos:
            regions.append((pos, a))
        pos = max(pos, b)
    if duration > pos:
        regions.append((pos, duration))
    out = []
    for a, b in regions:
        a, b = max(0.0, a - PAD), min(duration, b + PAD)
        if b - a < 0.3:
            continue
        while b - a > chunk_seconds:
            out.append((a, a + chunk_seconds))
            a += chunk_seconds
        out.append((a, b))
    return out


def split_audio(src: Path, workdir: Path, chunk_seconds: int) -> list[tuple[Path, float]]:
    """Mono 16 kHz Opus pieces of the speech in `src` and their offsets (seconds) in the recording.

    MediaRecorder's webm has gaps in its timestamps when the input is silent; aresample=async fills them
    with silence, so a sample position in the WAV is the real time since the recording started (the
    caption timeline depends on it)."""
    workdir.mkdir(exist_ok=True)
    for old in workdir.glob("part-*.ogg"):
        old.unlink()
    wav = workdir / "full.wav"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", str(src), "-ac", "1", "-ar", "16000",
                        "-af", f"aresample=async=1:first_pts=0,silencedetect=noise={SILENCE_DB}dB:d={SILENCE_SECONDS}",
                        "-c:a", "pcm_s16le",
                        str(wav)], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise SystemExit(f"ffmpeg failed: {r.stderr[-500:]}")
    duration = max(0.0, (wav.stat().st_size - 44) / 32000)
    parts = []
    for i, (a, b) in enumerate(speech_regions(parse_silences(r.stderr, duration), duration, chunk_seconds)):
        out = workdir / f"part-{i:03d}.ogg"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}",
                        "-i", str(wav), "-c:a", "libopus", "-b:a", "24k", str(out)], check=True, timeout=600)
        parts.append((out, a))
    wav.unlink()
    return parts


def multipart(fields: dict, file_field: str, path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
            f"filename=\"{path.name}\"\r\nContent-Type: audio/ogg\r\n\r\n").encode()
    out += path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def stt_request(path: Path, *, base_url: str, model: str, language: str, prompt: str, key: str) -> dict:
    fields = {"model": model, "response_format": "verbose_json", "temperature": "0", "prompt": prompt}
    if language:
        fields["language"] = language
    body, ctype = multipart(fields, "file", path)
    url = base_url.rstrip("/") + "/audio/transcriptions"
    for attempt in range(6):
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": ctype, "User-Agent": "meet-minutes-bot"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code == 429 or e.code >= 500:
                wait = int(e.headers.get("retry-after") or 0) or 20 * (attempt + 1)
                log(f"stt {e.code}, retry in {wait}s: {detail}")
                time.sleep(min(wait, 600))
                continue
            raise RuntimeError(f"stt {e.code}: {detail}") from e
    raise RuntimeError("stt: retries exhausted")


def fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def hallucination_patterns(language: str) -> re.Pattern | None:
    """Phrases Whisper tends to invent on silence, one regex per line in hallucinations.<lang>.txt."""
    try:
        text = resources.files("meet_minutes").joinpath(f"prompts/hallucinations.{language}.txt").read_text()
    except (FileNotFoundError, OSError):
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    return re.compile("^(" + "|".join(lines) + ")", re.I) if lines else None


def clean_spans(chunks: list[dict], offsets: list[float] | int,
                junk: re.Pattern | None = None) -> list[tuple[float, float, str]]:
    """Flatten verbose_json responses (one per piece) into (start, end, text) in absolute seconds, dropping noise.

    `offsets`: where every piece starts in the recording, or one number for back-to-back pieces of that length.

    Dropped: empty text, known silence hallucinations, segments the model marks as non-speech,
    short low-confidence phrases, and the same short phrase repeated (an echo of the prompt).
    """
    segments: list[tuple[float, float, str]] = []
    for i, res in enumerate(chunks):
        offset = i * offsets if isinstance(offsets, (int, float)) else offsets[i]
        for s in res.get("segments") or [{"start": 0, "text": res.get("text", "")}]:
            text = (s.get("text") or "").strip()
            if not text or (junk and junk.match(text)) or s.get("no_speech_prob", 0) > 0.8:
                continue
            if len(text.split()) <= 3 and s.get("avg_logprob", 0) < -1.0:
                continue
            start = offset + float(s.get("start", 0))
            segments.append((start, offset + float(s.get("end", s.get("start", 0))), text))
    short = [txt for _, _, txt in segments if len(txt.split()) <= 3]
    return [seg for seg in segments if len(seg[2].split()) > 3 or short.count(seg[2]) < 2]


def clean_segments(chunks: list[dict], offsets: list[float] | int,
                   junk: re.Pattern | None = None) -> list[tuple[float, str]]:
    """clean_spans without the end times: (absolute seconds, text)."""
    return [(s, text) for s, _, text in clean_spans(chunks, offsets, junk)]


def transcript_lines(segments: list[tuple[float, float, str]], turns: list[tuple[float, float, str]]) -> list[str]:
    """Lines "[h:mm:ss] Name: text" when the speaker is known, "[h:mm:ss] text" otherwise."""
    return [f"[{fmt_ts(t)}] {name}: {text}" if name else f"[{fmt_ts(t)}] {text}"
            for t, name, text in speakers.label(segments, turns)]


def transcribe(run: Path, cfg: dict) -> Path:
    audio = run / "audio.webm"
    if not audio.exists() or audio.stat().st_size < 10000:
        raise SystemExit(f"no audio in {run}")
    key = secret("STT_API_KEY")
    names = ", ".join(cfg.get("participants") or [])
    prompt = cfg["meeting_title"] + (f". Participants: {names}." if names else ".")
    chunk = int(cfg["chunk_seconds"])
    parts = split_audio(audio, run / "parts", chunk)
    log(f"{len(parts)} parts with speech")
    raw = []
    for i, (part, offset) in enumerate(parts):
        kw = dict(base_url=cfg["stt_base_url"], language=cfg["language"], prompt=prompt, key=key)
        try:
            res = stt_request(part, model=cfg["stt_model"], **kw)
        except RuntimeError as e:
            if not cfg.get("stt_fallback_model"):
                raise
            log(f"{cfg['stt_model']} failed ({e}), fallback {cfg['stt_fallback_model']}")
            res = stt_request(part, model=cfg["stt_fallback_model"], **kw)
        raw.append(dict(res, offset=offset))
        log(f"part {i + 1}/{len(parts)} done")
    (run / "transcript.json").write_text(json.dumps(raw, ensure_ascii=False))
    segments = clean_spans(raw, [p[1] for p in parts], hallucination_patterns(cfg["language"]))
    turns = speakers.rename(speakers.load_turns(run), cfg.get("participants"), cfg.get("speaker_aliases"))
    log("caption speakers: " + (", ".join(sorted({n for _, _, n in turns})) or "none"))
    lines = transcript_lines(segments, turns)
    out = run / "transcript.txt"
    out.write_text("\n".join(lines) + "\n")
    named = sum(1 for t, name, _ in speakers.label(segments, turns) if name)
    log(f"transcript: {len(lines)} lines, {named} with a speaker name ({len(turns)} caption turns)")
    return out
