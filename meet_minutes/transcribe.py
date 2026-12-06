"""audio.webm -> transcript.txt through any OpenAI-compatible speech-to-text endpoint.

The recording is split into mono 16 kHz Opus chunks with ffmpeg (each well under the usual
25 MB upload limit) and every chunk is sent to `<stt_base_url>/audio/transcriptions`.
There is no speaker diarization: the transcript is one timestamped stream of text.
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

from .config import secret


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def split_audio(src: Path, workdir: Path, chunk_seconds: int) -> list[Path]:
    workdir.mkdir(exist_ok=True)
    for old in workdir.glob("part-*.ogg"):
        old.unlink()
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k",
           "-f", "segment", "-segment_time", str(chunk_seconds), "-reset_timestamps", "1",
           str(workdir / "part-%03d.ogg")]
    subprocess.run(cmd, check=True, timeout=1800)
    return sorted(workdir.glob("part-*.ogg"))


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


def clean_segments(chunks: list[dict], chunk_seconds: int, junk: re.Pattern | None = None) -> list[tuple[float, str]]:
    """Flatten verbose_json responses (one per chunk) into (absolute seconds, text), dropping noise.

    Dropped: empty text, known silence hallucinations, segments the model marks as non-speech,
    short low-confidence phrases, and the same short phrase repeated (an echo of the prompt).
    """
    segments: list[tuple[float, str]] = []
    for i, res in enumerate(chunks):
        offset = i * chunk_seconds
        for s in res.get("segments") or [{"start": 0, "text": res.get("text", "")}]:
            text = (s.get("text") or "").strip()
            if not text or (junk and junk.match(text)) or s.get("no_speech_prob", 0) > 0.8:
                continue
            if len(text.split()) <= 3 and s.get("avg_logprob", 0) < -1.0:
                continue
            segments.append((offset + float(s.get("start", 0)), text))
    short = [txt for _, txt in segments if len(txt.split()) <= 3]
    return [(t, txt) for t, txt in segments if len(txt.split()) > 3 or short.count(txt) < 2]


def transcribe(run: Path, cfg: dict) -> Path:
    audio = run / "audio.webm"
    if not audio.exists() or audio.stat().st_size < 10000:
        raise SystemExit(f"no audio in {run}")
    key = secret("STT_API_KEY")
    names = ", ".join(cfg.get("participants") or [])
    prompt = cfg["meeting_title"] + (f". Participants: {names}." if names else ".")
    chunk = int(cfg["chunk_seconds"])
    parts = split_audio(audio, run / "parts", chunk)
    log(f"{len(parts)} parts")
    raw = []
    for i, part in enumerate(parts):
        kw = dict(base_url=cfg["stt_base_url"], language=cfg["language"], prompt=prompt, key=key)
        try:
            res = stt_request(part, model=cfg["stt_model"], **kw)
        except RuntimeError as e:
            if not cfg.get("stt_fallback_model"):
                raise
            log(f"{cfg['stt_model']} failed ({e}), fallback {cfg['stt_fallback_model']}")
            res = stt_request(part, model=cfg["stt_fallback_model"], **kw)
        raw.append(res)
        log(f"part {i + 1}/{len(parts)} done")
    (run / "transcript.json").write_text(json.dumps(raw, ensure_ascii=False))
    segments = clean_segments(raw, chunk, hallucination_patterns(cfg["language"]))
    lines = [f"[{fmt_ts(t)}] {txt}" for t, txt in segments]
    out = run / "transcript.txt"
    out.write_text("\n".join(lines) + "\n")
    log(f"transcript: {len(lines)} lines")
    return out
