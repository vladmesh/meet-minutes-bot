"""transcript.txt (+ the previous report) -> report.txt through an LLM.

Backends (config "llm"):
  {"backend": "openai", "base_url": "...", "model": "..."}
      any OpenAI-compatible /chat/completions endpoint; key in LLM_API_KEY.
  {"backend": "command", "command": ["claude", "-p", "--output-format", "text"]}
      any program that reads the prompt on stdin and prints the report on stdout, for example
      the Claude Code CLI on a subscription, `llm`, or a local model wrapper.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from importlib import resources
from pathlib import Path

from . import glossary
from .config import secret

NO_PREVIOUS = "(none, this is the first report)"


def prompt_template(cfg: dict) -> str:
    if cfg.get("report_prompt_file"):
        return Path(cfg["report_prompt_file"]).read_text()
    lang = cfg.get("report_language") or cfg.get("language") or "en"
    files = resources.files("meet_minutes").joinpath("prompts")
    name = f"report.{lang}.txt"
    return files.joinpath(name if files.joinpath(name).is_file() else "report.en.txt").read_text()


def previous_report(runs_dir: Path, current: str) -> str:
    """The newest report.txt of a dated run (YYYY-MM-DD...) older than `current`."""
    if not runs_dir.is_dir():
        return NO_PREVIOUS
    runs = sorted(p for p in runs_dir.iterdir()
                  if p.is_dir() and p.name[:4].isdigit() and p.name < current
                  and (p / "report.txt").exists())
    return (runs[-1] / "report.txt").read_text().strip() if runs else NO_PREVIOUS


def build_prompt(cfg: dict, date: str, transcript: str, previous: str) -> str:
    template = prompt_template(cfg).replace("\\\n", "")
    words = glossary.report_section(cfg)
    text = template.format(
        title=cfg["meeting_title"], date=date,
        participants=", ".join(cfg.get("participants") or []) or "(not listed)",
        previous=previous, transcript=transcript, glossary=words)
    if words and "{glossary}" not in template:  # a custom template without the placeholder
        text += "\n\n" + words
    return text


def complete(cfg: dict, prompt: str, cwd: Path | None = None, llm: dict | None = None, timeout: int = 900) -> str:
    """The LLM's answer to `prompt` with `llm` (default: the config's "llm")."""
    llm = llm or cfg["llm"]
    backend = llm.get("backend", "openai")
    if backend == "command":
        cmd = llm["command"]
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                           cwd=str(cwd) if cwd else None, env=dict(os.environ))
        if r.returncode != 0 or not r.stdout.strip():
            raise SystemExit(f"{cmd[0]} failed rc={r.returncode}: {r.stderr[:500]}")
        return r.stdout.strip()
    if backend == "openai":
        body = json.dumps({"model": llm["model"], "temperature": 0.2,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request(llm["base_url"].rstrip("/") + "/chat/completions", data=body,
                                     method="POST", headers={
                                         "Authorization": f"Bearer {secret('LLM_API_KEY')}",
                                         "Content-Type": "application/json",
                                         "User-Agent": "meet-minutes-bot"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
        return data["choices"][0]["message"]["content"].strip()
    raise SystemExit(f"unknown llm backend {backend!r}")


def report(run: Path, cfg: dict, date: str) -> Path:
    transcript = (run / "transcript.txt").read_text()
    prompt = build_prompt(cfg, date, transcript, previous_report(run.parent, run.name))
    out = run / "report.txt"
    out.write_text(complete(cfg, prompt, cwd=run) + "\n")
    print("report written:", out, flush=True)
    return out
