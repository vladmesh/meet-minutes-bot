from meet_minutes.transcribe import clean_segments, fmt_ts, hallucination_patterns


def test_fmt_ts():
    assert fmt_ts(0) == "0:00:00"
    assert fmt_ts(3725.9) == "1:02:05"


def test_clean_segments_offsets_and_filters():
    chunks = [
        {"segments": [
            {"start": 1.0, "text": " Alice: I shipped the landing page this week. "},
            {"start": 20.0, "text": "Thanks for watching", "avg_logprob": -0.2},
            {"start": 40.0, "text": "", "avg_logprob": -0.1},
            {"start": 50.0, "text": "background noise segment here", "no_speech_prob": 0.95},
        ]},
        {"segments": [
            {"start": 5.0, "text": "Bob: the demo slipped to Friday, sorry."},
            {"start": 9.0, "text": "Uh huh", "avg_logprob": -1.5},
        ]},
    ]
    out = clean_segments(chunks, 300, hallucination_patterns("en"))
    assert out == [
        (1.0, "Alice: I shipped the landing page this week."),
        (305.0, "Bob: the demo slipped to Friday, sorry."),
    ]


def test_repeated_short_phrase_is_dropped():
    chunks = [{"segments": [
        {"start": 0, "text": "Weekly sync."},
        {"start": 30, "text": "Weekly sync."},
        {"start": 60, "text": "Okay."},
        {"start": 90, "text": "Carol talked about the hiring plan for next month."},
    ]}]
    texts = [t for _, t in clean_segments(chunks, 300)]
    assert texts == ["Okay.", "Carol talked about the hiring plan for next month."]


def test_plain_text_response_without_segments():
    out = clean_segments([{"text": "Just one long line of speech here."}], 300)
    assert out == [(0.0, "Just one long line of speech here.")]


def test_unknown_language_has_no_patterns():
    assert hallucination_patterns("xx") is None


def test_silences_from_ffmpeg_log():
    from meet_minutes.transcribe import parse_silences

    log = ("[silencedetect @ 0x1] silence_start: -0.01\n[silencedetect @ 0x1] silence_end: 173.7 | "
           "silence_duration: 173.7\n[silencedetect @ 0x1] silence_start: 258.9\n")
    assert parse_silences(log, 450.0) == [(0.0, 173.7), (258.9, 450.0)]


def test_speech_regions_cut_long_silences_and_long_pieces():
    from meet_minutes.transcribe import speech_regions

    assert speech_regions([(0.0, 173.7), (258.9, 450.0)], 450.0, 300) == [(173.2, 259.4)]
    assert speech_regions([], 700.0, 300) == [(0.0, 300.0), (300.0, 600.0), (600.0, 700.0)]
    assert speech_regions([(0.0, 450.0)], 450.0, 300) == []


def test_offsets_per_piece():
    chunks = [{"segments": [{"start": 0.5, "end": 4.0, "text": "First piece after a long silence."}]},
              {"segments": [{"start": 1.0, "end": 3.0, "text": "Second piece much later in the call."}]}]
    assert clean_segments(chunks, [173.2, 900.0]) == [
        (173.7, "First piece after a long silence."), (901.0, "Second piece much later in the call.")]
