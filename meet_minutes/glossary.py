"""Config "glossary": the group's own words, so speech-to-text and the report get them right.

Each entry is a string:
  "Пасека"                          a term as it must be written;
  "сайт Хасана -> сайд-хассл"       a known mishearing and its right form ("→" works too).
The right forms go to the STT engine as a hint (Whisper "prompt"), and the whole list goes to the
report prompt with the instruction to fix similar-sounding errors in the transcript.
"""
from __future__ import annotations

import re

ARROW = re.compile(r"\s*(?:->|→)\s*")
STT_PROMPT_CHARS = 600  # Whisper reads only the last ~224 tokens of the prompt


def parse(cfg: dict) -> tuple[list[str], list[tuple[str, str]]]:
    """(terms in their right form, without duplicates; [(heard, right), ...])."""
    terms: list[str] = []
    fixes: list[tuple[str, str]] = []
    for item in cfg.get("glossary") or []:
        item = str(item).strip()
        if not item:
            continue
        parts = ARROW.split(item, maxsplit=1)
        if len(parts) == 2 and parts[0] and parts[1]:
            fixes.append((parts[0], parts[1]))
            right = parts[1]
        else:
            right = item
        if right not in terms:
            terms.append(right)
    return terms, fixes


def stt_prompt(cfg: dict) -> str:
    """Hint for the STT engine: title, participants and the glossary's right forms, kept short."""
    names = ", ".join(cfg.get("participants") or [])
    text = cfg["meeting_title"] + (f". Participants: {names}." if names else ".")
    terms, _ = parse(cfg)
    if terms:
        text += " " + ", ".join(terms) + "."
    return text[:STT_PROMPT_CHARS]


def report_section(cfg: dict) -> str:
    """Glossary block for the report prompt, or "" when the config has none."""
    terms, fixes = parse(cfg)
    if not terms:
        return ""
    lines = ["Glossary (the group's own words; speech recognition often mishears them). Write these "
             "terms exactly like this, and fix similar-sounding errors in the transcript to them:"]
    lines += [f"- {t}" for t in terms]
    if fixes:
        lines.append("Known mishearings (heard -> right):")
        lines += [f"- {h} -> {r}" for h, r in fixes]
    return "\n".join(lines)
