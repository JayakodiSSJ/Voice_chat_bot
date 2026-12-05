from voice_stream import SentenceStreamer, clean_for_speech


def run(pieces):
    s = SentenceStreamer()
    out = []
    for piece in pieces:
        out += s.feed(piece)
    return out + s.flush()


def test_sentences_emit_as_soon_as_they_end():
    s = SentenceStreamer()
    assert s.feed("Hello there, how are you doing today") == []
    assert s.feed(". I am fine ") == ["Hello there, how are you doing today."]
    assert s.feed("thanks for asking!") == []
    assert s.flush() == ["I am fine thanks for asking!"]


def test_abbreviation_and_decimal_do_not_split():
    out = run(["The plan costs Rs. 1500 per month and has 1.5 GB of data. Anything else?"])
    assert out == ["The plan costs Rs. 1500 per month and has 1.5 GB of data.", "Anything else?"]


def test_short_fragment_merges_with_next():
    assert run(["OK. That works for me, thank you very much."]) == ["OK. That works for me, thank you very much."]


def test_sinhala_sentences_split_on_full_stop_and_question_mark():
    out = run(["ඔයාට කොහොමද අද දවස ගියේ? මම ඔයාට උදව් කරන්න ඉන්නවා. ඔයාට අවශ්‍ය දේ කියන්න."])
    assert len(out) == 3 and out[0].endswith("?")


def test_first_chunk_may_end_at_comma_when_long():
    s = SentenceStreamer()
    got = s.feed("Thank you for asking about the router, it comes with a free installation and a one year warranty")
    assert got == ["Thank you for asking about the router,"] or got[0].startswith("Thank you for asking")
    assert got and got[0].endswith(",")


def test_markdown_and_links_removed():
    assert clean_for_speech("**Plan** [details](http://x.y)\n- item") == "Plan details item"
    assert clean_for_speech("See https://example.com now") == "See now"


def test_newline_ends_sentence_and_flush_returns_tail():
    assert run(["First line is long enough\nsecond line is also long enough"]) == [
        "First line is long enough",
        "second line is also long enough",
    ]


def test_short_tail_is_not_lost():
    assert run(["Sure, I can help with that today. Ok"]) == ["Sure, I can help with that today.", "Ok"]


def test_emoji_removed_but_sinhala_conjuncts_kept():
    from voice_stream import clean_for_speech

    # "ක්‍රියා" uses a zero-width joiner and must survive; the emoji must not.
    text = "ක්‍රියා කරන්න 😊🦁 ස්තූතියි 👍🏽 ok ❤️"
    out = clean_for_speech(text)
    assert "‍" in out
    assert not any(ch in out for ch in "😊🦁👍❤️")
    assert "ස්තූතියි" in out and "ok" in out
