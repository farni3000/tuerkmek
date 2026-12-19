"""Sprachantwort-Vergleich: türkische Normalisierung und Feedback-Texte."""

from turkmek import speech
from turkmek.content import load_words

WORDS = {word["id"]: word for word in load_words()}


def test_normalize_uses_turkish_case():
    assert speech.normalize("KAPI") == "kapı"
    assert speech.normalize("İSTANBUL") == "istanbul"
    assert speech.normalize("IŞIK") == "ışık"
    assert speech.normalize("ŞEKER") == "şeker"


def test_normalize_strips_punctuation_and_space():
    assert speech.normalize("  Kapıyı  kapatır mısın?! ") == "kapıyı kapatır mısın"
    assert speech.normalize("Türkiye'de") == "türkiye de"


def test_normalize_fold_removes_diacritics():
    assert speech.normalize("Kapıyı kapatır mısın?", fold=True) == \
        "kapiyi kapatir misin"
    assert speech.normalize("İstanbul", fold=True) == "istanbul"


def test_levenshtein():
    assert speech.levenshtein("kapı", "kapı") == 0
    assert speech.levenshtein("kapi", "kapı") == 1
    assert speech.levenshtein("kitap", "kıtap") == 1
    assert speech.levenshtein("", "ev") == 2


def test_exact_word():
    result = speech.evaluate(WORDS["kapi"], "Kapı.")
    assert result.status == speech.EXACT
    assert result.target == "word"
    assert result.understood is True


def test_word_without_diacritics_is_understood():
    result = speech.evaluate(WORDS["kapi"], "kapi")
    assert result.status == speech.CLOSE
    assert result.target == "word"
    assert result.expected == "kapı"
    assert result.heard == "kapi"


def test_example_sentence_is_accepted():
    result = speech.evaluate(WORDS["kapi"], "Kapıyı kapatır mısın?")
    assert result.status == speech.EXACT
    assert result.target == "sentence"


def test_sentence_with_folded_diacritics_is_understood():
    result = speech.evaluate(WORDS["kapi"], "kapıyı kapatır misin")
    assert result.status == speech.CLOSE
    assert result.target == "sentence"


def test_one_letter_slip_in_longer_word_is_understood():
    result = speech.evaluate(WORDS["sandalye"], "sandalyen")
    assert result.status == speech.CLOSE
    assert result.distance == 1


def test_short_word_is_not_fuzzed():
    # "su" vs "sa" ist ein anderes Wort, kein Tippfehler.
    result = speech.evaluate(WORDS["su"], "sa")
    assert result.status == speech.MISS


def test_wrong_word_is_a_miss():
    result = speech.evaluate(WORDS["kapi"], "masa")
    assert result.status == speech.MISS
    assert result.understood is False


def test_empty_transcript_is_a_miss():
    result = speech.evaluate(WORDS["kapi"], " ... ")
    assert result.status == speech.MISS
    assert speech.normalize(result.heard) == ""


def test_feedback_exact_with_count():
    result = speech.evaluate(WORDS["kapi"], "kapı")
    text = speech.feedback(result, "ok")
    assert speech.PERFECT_TEXT in text
    assert "kapı" in text
    assert "zählt als gewusst" in text


def test_feedback_close_shows_expected_and_heard():
    result = speech.evaluate(WORDS["kapi"], "kapi")
    text = speech.feedback(result, "ok")
    assert speech.UNDERSTOOD_TEXT in text
    assert "Erwartet: kapı" in text
    assert "Gehört: kapi" in text


def test_feedback_miss_has_no_count_line():
    result = speech.evaluate(WORDS["kapi"], "masa")
    text = speech.feedback(result, None)
    assert speech.TRY_AGAIN_TEXT in text
    assert "Gehört: masa" in text
    assert "zählt als gewusst" not in text


def test_feedback_nothing_heard():
    result = speech.evaluate(WORDS["kapi"], " ")
    text = speech.feedback(result, None)
    assert speech.NOTHING_HEARD_TEXT in text


def test_feedback_stale_mentions_not_counted():
    result = speech.evaluate(WORDS["kapi"], "kapı")
    text = speech.feedback(result, "stale")
    assert "zu alt" in text
    assert "zählt als gewusst" not in text


def test_feedback_duplicate_has_no_extra_line():
    result = speech.evaluate(WORDS["kapi"], "kapı")
    text = speech.feedback(result, "duplicate")
    assert text == f"{speech.PERFECT_TEXT}\nkapı"


def test_full_clip_word_and_sentence_is_accepted():
    result = speech.evaluate(WORDS["kapi"], "Kapı. Kapıyı kapatır mısın?")
    assert result.status == speech.EXACT
    assert result.target == "both"


def test_sentence_wins_over_word_inside_it():
    result = speech.evaluate(WORDS["kapi"], "Kapıyı kapatır mısın?")
    assert result.target == "sentence"


def test_filler_prefix_does_not_break_sentence():
    result = speech.evaluate(WORDS["su"], "Hıh. Su içiyorum.")
    assert result.status == speech.EXACT
    assert result.target == "sentence"


def test_word_inside_longer_word_does_not_count():
    # "ev" darf nicht in "evet" gefunden werden.
    result = speech.evaluate({"tr": "ev", "example": {"tr": "Ev çok güzel."}},
                             "Evet")
    assert result.status == speech.MISS
