import sys

from meet_minutes import config, report


def cfg(**over):
    c = config.load("/nonexistent/config.json")
    c.update(over)
    return c


def test_previous_report_picks_newest_older_dated_run(tmp_path):
    for name, text in (("2030-01-02", "first"), ("2030-01-09", "second"), ("2030-01-16", "current"),
                       ("selftest", "ignored")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "report.txt").write_text(text)
    assert report.previous_report(tmp_path, "2030-01-16") == "second"
    assert report.previous_report(tmp_path, "2030-01-02") == report.NO_PREVIOUS


def test_build_prompt_fills_everything():
    c = cfg(meeting_title="Weekly sync", participants=["Alice", "Bob"])
    text = report.build_prompt(c, "16.01", "[0:00:01] Alice: shipped v2", "(none)")
    assert "Weekly sync 16.01" in text
    assert "Alice, Bob" in text
    assert "[0:00:01] Alice: shipped v2" in text
    assert "{" not in text.replace("{title}", "")  # no unfilled placeholders
    assert "\\\n" not in text


def test_report_language_selects_template():
    assert "Planned" in report.prompt_template(cfg(language="en"))
    assert "EMPTY_MEETING" in report.prompt_template(cfg(language="ru"))
    assert "Planned" in report.prompt_template(cfg(language="xx"))  # falls back to English


def test_command_backend_reads_stdin_and_returns_stdout(tmp_path):
    c = cfg(llm={"backend": "command",
                 "command": [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"]})
    assert report.complete(c, "alice: done", cwd=tmp_path) == "ALICE: DONE"
