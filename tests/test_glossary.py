from meet_minutes import config, glossary, report, telegram, transcribe

GLOSSARY = ["Пасека", "сайт Хасана -> сайд-хассл", "сайт-хасл → сайд-хассл", "Hero's Journey"]


def cfg(**over):
    c = config.load("/nonexistent/config.json")
    c.update(over)
    return c


def test_parse_terms_and_mishearings():
    terms, fixes = glossary.parse({"glossary": GLOSSARY + ["", "  "]})
    assert terms == ["Пасека", "сайд-хассл", "Hero's Journey"]
    assert fixes == [("сайт Хасана", "сайд-хассл"), ("сайт-хасл", "сайд-хассл")]
    assert glossary.parse({}) == ([], [])


def test_stt_prompt_carries_right_forms_only():
    c = cfg(meeting_title="Мастермайнд", participants=["Влад", "Никита"], glossary=GLOSSARY)
    text = glossary.stt_prompt(c)
    assert text.startswith("Мастермайнд. Participants: Влад, Никита.")
    assert "сайд-хассл" in text and "Пасека" in text
    assert "Хасана" not in text  # the mishearing itself is never suggested to the engine
    assert len(glossary.stt_prompt(cfg(glossary=["слово"] * 500))) <= glossary.STT_PROMPT_CHARS
    assert glossary.stt_prompt(cfg(meeting_title="Sync")) == "Sync."


def test_stt_request_receives_glossary_prompt(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    (run / "audio.webm").write_bytes(b"x" * 20000)
    seen = []
    monkeypatch.setenv("STT_API_KEY", "k")
    monkeypatch.setattr(transcribe, "split_audio", lambda *a: [(run / "audio.webm", 0.0)])
    monkeypatch.setattr(transcribe, "stt_request",
                        lambda path, **kw: seen.append(kw["prompt"]) or {"segments": []})
    transcribe.transcribe(run, cfg(meeting_title="Мастермайнд", language="ru", glossary=GLOSSARY))
    assert seen and "сайд-хассл" in seen[0]


def test_report_prompt_asks_to_fix_mishearings():
    c = cfg(language="ru", meeting_title="Мастермайнд", glossary=GLOSSARY)
    text = report.build_prompt(c, "10.12", "[0:31:34] Никита: закончить сайт Хасана", "(none)")
    assert "сайт Хасана -> сайд-хассл" in text
    assert "fix similar-sounding errors" in text
    assert "{glossary}" not in text
    plain = report.build_prompt(cfg(language="ru"), "10.12", "t", "(none)")
    assert "Glossary" not in plain and "{" not in plain


def test_custom_template_without_placeholder_still_gets_glossary(tmp_path):
    tpl = tmp_path / "t.txt"
    tpl.write_text("{title} {date}\n{transcript}")
    text = report.build_prompt(cfg(report_prompt_file=str(tpl), glossary=["Пасека"]), "10.12", "t", "")
    assert text.endswith("- Пасека")


def test_to_html_bolds_names_and_headings_and_escapes():
    text = ("Мастермайнд 10.12\n\nВыполнено:\n\nВлад\n1) посты - да, <0 лайков> & ок\n\n"
            "Амир:\n1) проект по залу: в процессе\n\nПланы:")
    out = telegram.to_html(text, ["Влад", "Амир (Амиржан)"])
    assert out.splitlines() == [
        "<b>Мастермайнд 10.12</b>", "", "<b>Выполнено:</b>", "", "<b>Влад</b>",
        "1) посты - да, &lt;0 лайков&gt; &amp; ок", "", "<b>Амир:</b>",
        "1) проект по залу: в процессе", "", "<b>Планы:</b>"]


def test_send_html_falls_back_to_plain_on_parse_error(tmp_path, monkeypatch):
    (tmp_path / "report.txt").write_text("Sync 16.01\n\nAlice\n1) a & b\n")
    calls = []

    def fake(method, payload):
        calls.append(payload)
        if payload.get("parse_mode"):
            return {"ok": False, "description": "Bad Request: can't parse entities"}
        return {"ok": True, "result": {"message_id": 7}}

    monkeypatch.setattr(telegram, "bot_api", fake)
    assert telegram.send(tmp_path, cfg(telegram_chat_id=-1, participants=["Alice"]), live=True)
    assert calls[0]["parse_mode"] == "HTML" and "<b>Alice</b>" in calls[0]["text"]
    assert "parse_mode" not in calls[1] and calls[1]["text"].endswith("1) a & b")
