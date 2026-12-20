"""Versand-Flow ohne Netz: der Tick darf nie zweimal dieselbe Karte schicken."""

import asyncio
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from turkmek import grammar
from turkmek.bot import (
    handle_callback, handle_message, local_now, send_bit, tick,
)
from turkmek.config import AUDIO_DIR, BITS_DIR, CARDS_DIR
from turkmek.content import load_words
from turkmek.grammar import load_bits
from turkmek.store import Store

NOW = datetime(2026, 11, 6, 8, 30)  # Freitag
NOON = datetime(2026, 11, 6, 13, 0)
BITS = {bit["id"]: bit for bit in load_bits()}


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.voices = []

    async def send_photo(self, chat_id, path, caption, reply_markup=None):
        self.sent.append(
            {"chat": chat_id, "path": path, "caption": caption,
             "markup": reply_markup}
        )
        return {"message_id": 500 + len(self.sent)}

    async def send_voice(self, chat_id, path, caption=None, reply_to=None,
                         disable_notification=False, reply_markup=None):
        self.voices.append(
            {"chat": chat_id, "path": path, "reply_to": reply_to,
             "silent": disable_notification, "caption": caption,
             "markup": reply_markup}
        )
        return {"message_id": 800 + len(self.voices)}


class CommandTelegram(FakeTelegram):
    def __init__(self):
        super().__init__()
        self.messages = []

    async def send_message(self, chat_id, text, reply_markup=None,
                           reply_to=None):
        self.messages.append(text)
        return {"message_id": 900 + len(self.messages)}


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "test.db")
    words = {word["id"]: word for word in load_words()}
    store.sync_items(words.keys(), NOW)
    store.sync_bits(BITS.keys(), NOW)
    store.sync_was(words.keys(), NOW)
    store.set_setting("chat_id", "1234")

    cfg = SimpleNamespace(
        tz="Europe/Berlin",
        slots=[time(8, 30), time(13, 0), time(20, 0)],
        weekend_off=False,
        slot_window=15,
        cards_dir=CARDS_DIR,
        bits_dir=BITS_DIR,
        audio_dir=AUDIO_DIR,
        audio=True,
        stt=True,
        stt_model="small",
        token="test",
    )
    yield store, cfg, words
    store.close()


def run(coro):
    return asyncio.run(coro)


def test_tick_sends_once(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is True
    assert len(telegram.sent) == 1

    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is False
    assert len(telegram.sent) == 1


def test_tick_outside_the_window_does_nothing(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    late = NOW + timedelta(minutes=40)
    assert run(tick(telegram, store, cfg, words, BITS, now=late)) is False
    assert telegram.sent == []


def test_tick_respects_pause(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    store.set_setting("pause_until", "2026-11-20T00:00")

    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is False
    assert telegram.sent == []


def test_tick_without_chat_does_nothing(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    store.set_setting("chat_id", "")

    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is False
    assert telegram.sent == []


def test_delivery_is_recorded_and_answerable(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    run(tick(telegram, store, cfg, words, BITS, now=NOW))

    row = store.delivery("08:30", NOW.date())
    assert row is not None
    assert row["status"] == "sent"
    assert row["message_id"] == 501

    item_id, status = store.answer(row["id"], "y", NOW)
    assert status == "ok"
    assert item_id == row["item_id"]


def test_tick_sends_voice_after_card(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    run(tick(telegram, store, cfg, words, BITS, now=NOW))

    row = store.delivery("08:30", NOW.date())
    assert len(telegram.voices) == 1
    voice = telegram.voices[0]
    assert voice["path"] == AUDIO_DIR / "words" / f"{row['item_id']}.ogg"
    assert voice["reply_to"] == row["message_id"]
    assert voice["silent"] is True


def test_tick_sends_bit_voice_after_bit(env):
    store, cfg, words = env
    telegram, row = send_bit_for_test(store, cfg, words)

    # Der 13:00-Tick schickt erst die Karte, dann das Bit – beide mit Audio.
    assert len(telegram.voices) == 2
    bit_voice = telegram.voices[1]
    assert bit_voice["path"] == AUDIO_DIR / "bits" / f"{row['item_id']}.ogg"
    assert bit_voice["reply_to"] == row["message_id"]


def test_audio_off_sends_no_voice(env):
    store, cfg, words = env
    store.set_setting("audio", "0")
    telegram = FakeTelegram()
    run(tick(telegram, store, cfg, words, BITS, now=NOW))

    assert len(telegram.sent) == 1
    assert telegram.voices == []


def test_missing_audio_does_not_break_delivery(env, tmp_path):
    store, cfg, words = env
    cfg.audio_dir = tmp_path / "audio-fehlend"
    telegram = FakeTelegram()
    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is True

    assert len(telegram.sent) == 1
    assert telegram.voices == []
    assert store.delivery("08:30", NOW.date())["status"] == "sent"


def test_voice_failure_does_not_fail_delivery(env):
    store, cfg, words = env
    from turkmek.telegram import TelegramError

    class BrokenVoiceTelegram(FakeTelegram):
        async def send_voice(self, *args, **kwargs):
            raise TelegramError("Voice kaputt")

    telegram = BrokenVoiceTelegram()
    assert run(tick(telegram, store, cfg, words, BITS, now=NOW)) is True
    assert store.delivery("08:30", NOW.date())["status"] == "sent"


def test_send_failure_is_retried_and_then_given_up(env):
    store, cfg, words = env

    from turkmek.telegram import TelegramError

    class BrokenTelegram:
        async def send_photo(self, *args, **kwargs):
            raise TelegramError("kaputt")

    for _ in range(5):
        run(tick(BrokenTelegram(), store, cfg, words, BITS, now=NOW))

    row = store.delivery("08:30", NOW.date())
    assert row["status"] == "failed"
    assert row["attempts"] <= 3


class CallbackTelegram:
    def __init__(self):
        self.answers = []
        self.captions = []

    async def answer_callback(self, callback_id, text=None):
        self.answers.append(text)

    async def edit_caption(self, chat_id, message_id, caption,
                           reply_markup=None):
        self.captions.append(caption)


def callback_query(delivery_id, result):
    return {
        "id": "cb-1",
        "from": {"id": 1234},
        "data": f"a:{delivery_id}:{result}",
        "message": {
            "message_id": 1,
            "chat": {"id": 1234},
            "caption": "kapi — Tür",
        },
    }


def test_second_tap_is_a_duplicate(env):
    store, cfg, words = env
    now = local_now(cfg)
    delivery_id, _ = store.claim("kapi", "08:30", now.date(), "review", now)
    store.mark_sent(delivery_id, 1, now)
    telegram = CallbackTelegram()
    query = callback_query(delivery_id, "y")

    run(handle_callback(telegram, store, cfg, BITS, query))
    run(handle_callback(telegram, store, cfg, BITS, query))

    assert telegram.answers == ["✅ Doğru! · Gewusst",
                                "Zaten cevaplandı · schon beantwortet"]
    assert store.review_of("kapi")["reps"] == 1


def test_stale_tap_is_rejected_with_hint(env):
    store, cfg, words = env
    old = local_now(cfg) - timedelta(days=3)
    delivery_id, _ = store.claim("kapi", "08:30", old.date(), "review", old)
    store.mark_sent(delivery_id, 1, old)
    telegram = CallbackTelegram()

    run(handle_callback(telegram, store, cfg, BITS,
                        callback_query(delivery_id, "y")))

    assert telegram.answers == ["⌛ Çok geç · zu alt"]
    assert store.review_of("kapi")["reps"] == 0


def bit_query(delivery_id, action, caption="Belirtme · Akkusativ"):
    return {
        "id": "cb-bit",
        "from": {"id": 1234},
        "data": f"g:{delivery_id}:{action}",
        "message": {
            "message_id": 9,
            "chat": {"id": 1234},
            "caption": caption,
        },
    }


def send_bit_for_test(store, cfg, words):
    telegram = FakeTelegram()
    run(tick(telegram, store, cfg, words, BITS, now=NOON))
    row = store.delivery("bit", NOON.date())
    assert row is not None
    return telegram, row


def claim_bit_for_test(store, cfg, bit_id="akkusativ"):
    """Legt eine frische Bit-Lieferung relativ zur echten Uhrzeit an."""
    now = local_now(cfg)
    delivery_id, _ = store.claim(bit_id, "bit", now.date(), "bit", now)
    store.mark_sent(delivery_id, 1, now)
    return store.delivery_by_id(delivery_id)


def test_tick_sends_bit_after_card(env):
    store, cfg, words = env
    telegram, row = send_bit_for_test(store, cfg, words)

    assert len(telegram.sent) == 2
    assert row["kind"] == "bit"
    assert row["item_id"] in BITS
    bit_message = telegram.sent[1]
    assert bit_message["path"].parent == BITS_DIR
    assert bit_message["markup"]["inline_keyboard"][-1][0]["text"] == \
        grammar.RETIRE_TEXT

    # Ein zweiter Tick im selben Fenster schickt weder Karte noch Bit erneut.
    assert run(tick(telegram, store, cfg, words, BITS, now=NOON)) is False
    assert len(telegram.sent) == 2


def test_bit_is_not_sent_outside_window(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS,
                    now=NOON + timedelta(minutes=40))) is False
    assert telegram.sent == []
    assert store.delivery("bit", NOON.date()) is None


def test_bit_respects_pause(env):
    store, cfg, words = env
    store.set_setting("pause_until", "2026-11-20T00:00")
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS, now=NOON)) is False
    assert telegram.sent == []


def test_bit_respects_weekend(env):
    store, cfg, words = env
    cfg.weekend_off = True
    telegram = FakeTelegram()
    saturday = datetime(2026, 11, 7, 13, 0)

    assert run(tick(telegram, store, cfg, words, BITS, now=saturday)) is False
    assert telegram.sent == []


def test_correct_quiz_answer_does_not_retire(env):
    store, cfg, words = env
    row = claim_bit_for_test(store, cfg)
    bit = BITS[row["item_id"]]
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS,
        bit_query(row["id"], bit["answer"]),
    ))

    review = store.bit_review_of(row["item_id"])
    assert review["retired_at"] is None
    assert review["reps"] == 1
    assert review["last_result"] == "y"
    assert telegram.answers == [grammar.CORRECT_TEXT]
    assert grammar.CORRECT_TEXT in telegram.captions[0]


def test_wrong_quiz_answer_is_still_scheduled(env):
    store, cfg, words = env
    row = claim_bit_for_test(store, cfg)
    bit = BITS[row["item_id"]]
    wrong = (bit["answer"] + 1) % len(bit["options"])
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS,
        bit_query(row["id"], wrong),
    ))

    review = store.bit_review_of(row["item_id"])
    assert review["retired_at"] is None
    assert review["reps"] == 0
    assert review["last_result"] == "n"
    assert "Doğru:" in telegram.captions[0]


def test_retire_removes_bit_permanently(env):
    store, cfg, words = env
    row = claim_bit_for_test(store, cfg)
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(row["id"], "x")
    ))

    review = store.bit_review_of(row["item_id"])
    assert review["retired_at"] is not None
    assert grammar.RETIRED_TEXT in telegram.captions[0]

    # Nach dem Abschalten taucht genau dieses Bit nicht mehr auf.
    active = [r["bit_id"] for r in store.due_bits(NOON)]
    active += [r["bit_id"] for r in store.new_bits(NOON)]
    active += [r["bit_id"] for r in store.fallback_bits()]
    assert row["item_id"] not in active


def test_retire_still_works_after_quiz_answer(env):
    store, cfg, words = env
    row = claim_bit_for_test(store, cfg)
    bit = BITS[row["item_id"]]
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(row["id"], bit["answer"])
    ))
    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(row["id"], "x")
    ))

    assert store.bit_review_of(row["item_id"])["retired_at"] is not None


def test_retire_is_idempotent(env):
    store, cfg, words = env
    row = claim_bit_for_test(store, cfg)
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(row["id"], "x")
    ))
    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(row["id"], "x")
    ))

    assert telegram.answers[0] == grammar.RETIRED_TEXT
    assert telegram.answers[1] == grammar.ALREADY_TEXT


def test_retire_works_on_an_old_delivery(env):
    store, cfg, words = env
    old = NOON - timedelta(days=3)
    delivery_id, _ = store.claim("akkusativ", "bit", old.date(), "bit", old)
    store.mark_sent(delivery_id, 1, old)
    telegram = CallbackTelegram()

    run(handle_callback(
        telegram, store, cfg, BITS, bit_query(delivery_id, "x")
    ))

    assert store.bit_review_of("akkusativ")["retired_at"] is not None


def test_bit_answers_do_not_change_word_stats(env):
    store, cfg, words = env
    now = local_now(cfg)

    word_delivery, _ = store.claim("kapi", "08:30", now.date(), "review", now)
    store.mark_sent(word_delivery, 1, now)
    store.answer(word_delivery, "y", now)

    _, row = send_bit_for_test(store, cfg, words)
    store.answer_bit(row["id"], "y", NOON)

    stats = store.stats(NOON)
    assert stats["answered"] == 1
    assert stats["good"] == 1
    assert stats["accuracy"] == 1.0


def command_message(text):
    return {
        "from": {"id": 1234},
        "chat": {"id": 1234},
        "text": text,
    }


def test_audio_command_toggles_setting(env):
    store, cfg, words = env
    telegram = CommandTelegram()

    run(handle_message(telegram, store, cfg, words, BITS,
                       command_message("/audio aus")))
    assert store.get_setting("audio") == "0"
    assert telegram.messages == ["Ses kapalı · Audio aus"]

    run(handle_message(telegram, store, cfg, words, BITS,
                       command_message("/audio an")))
    assert store.get_setting("audio") == "1"
    assert telegram.messages[-1] == "Ses açık · Audio an"

    run(handle_message(telegram, store, cfg, words, BITS,
                       command_message("/audio")))
    assert "Audio ist an" in telegram.messages[-1]


def test_bit_command_sends_a_bit(env):
    store, cfg, words = env
    telegram = CommandTelegram()

    run(handle_message(
        telegram, store, cfg, words, BITS, command_message("/bit")
    ))

    assert len(telegram.sent) == 1
    assert telegram.messages == []
    assert len(store.bits_today(local_now(cfg).date())) == 1


def test_bit_command_works_during_pause(env):
    store, cfg, words = env
    store.set_setting("pause_until", "2099-01-01T00:00")
    telegram = CommandTelegram()

    run(handle_message(
        telegram, store, cfg, words, BITS, command_message("/bit")
    ))

    assert len(telegram.sent) == 1


def test_manual_bit_does_not_consume_the_daily_slot(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    assert run(send_bit(
        telegram, store, cfg, BITS, 1234, NOON.date(), NOON, manual=True
    )) is True
    assert store.delivery("bit", NOON.date()) is None

    # Der reguläre 13:00-Versand kommt danach noch – mit einem anderen Bit.
    assert run(tick(telegram, store, cfg, words, BITS, now=NOON)) is True
    row = store.delivery("bit", NOON.date())
    assert row is not None
    assert row["status"] == "sent"

    manual_ids = store.bits_today(NOON.date())
    assert row["item_id"] in manual_ids
    assert len(manual_ids) == 2


def test_manual_bits_do_not_repeat_today(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    run(send_bit(
        telegram, store, cfg, BITS, 1234, NOON.date(), NOON, manual=True
    ))
    run(send_bit(
        telegram, store, cfg, BITS, 1234, NOON.date(),
        NOON + timedelta(microseconds=1), manual=True,
    ))

    assert len(store.bits_today(NOON.date())) == 2
    assert len(telegram.sent) == 2


def test_bit_command_reports_when_nothing_is_available(env):
    store, cfg, words = env
    store.conn.execute(
        "UPDATE bit_reviews SET retired_at = '2026-01-01T00:00'"
    )
    store.conn.commit()
    telegram = CommandTelegram()

    run(handle_message(
        telegram, store, cfg, words, BITS, command_message("/bit")
    ))

    assert telegram.sent == []
    assert telegram.messages == ["Kein Bit verfügbar · bit yok"]


def test_bit_command_skips_todays_scheduled_bit(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    run(tick(telegram, store, cfg, words, BITS, now=NOON))
    scheduled = store.delivery("bit", NOON.date())
    assert scheduled is not None

    run(send_bit(
        telegram, store, cfg, BITS, 1234, NOON.date(),
        NOON + timedelta(seconds=1), manual=True,
    ))

    ids = store.bits_today(NOON.date())
    assert len(ids) == 2
    assert scheduled["item_id"] in ids


# ------------------------------------------------------------ Sprachantwort --

from turkmek import speech  # noqa: E402
from turkmek.bot import (  # noqa: E402
    VOICE_BIT_TEXT, VOICE_HINT_TEXT, VOICE_TOO_LONG_TEXT, handle_voice,
)
from turkmek.telegram import TelegramError  # noqa: E402


class VoiceTelegram:
    def __init__(self, fail_get=False):
        self.messages = []
        self.captions = []
        self.file_ids = []
        self.fail_get = fail_get

    async def get_file(self, file_id):
        self.file_ids.append(file_id)
        if self.fail_get:
            raise TelegramError("getFile kaputt")
        return "voice/file.ogg"

    async def download_file(self, file_path, max_bytes=10 * 1024 * 1024):
        return b"OggS"

    async def send_message(self, chat_id, text, reply_markup=None,
                           reply_to=None):
        self.messages.append(
            {"chat": chat_id, "text": text, "reply_to": reply_to}
        )
        return {"message_id": 1000 + len(self.messages)}

    async def edit_caption(self, chat_id, message_id, caption,
                           reply_markup=None):
        self.captions.append(
            {"chat": chat_id, "message_id": message_id, "caption": caption}
        )


@pytest.fixture
def fake_stt(monkeypatch):
    calls = []

    def fake(path, model_name=None):
        calls.append((path, model_name))
        return fake.transcript

    fake.transcript = "kapı"
    fake.calls = calls
    monkeypatch.setattr(speech, "transcribe", fake)
    return fake


def card_delivery(store, now, item_id="kapi", message_id=77):
    delivery_id, _ = store.claim(item_id, "08:30", now.date(), "review", now)
    store.mark_sent(delivery_id, message_id, now)
    return store.delivery_by_id(delivery_id)


def voice_message(reply_to=None, message_id=700, file_id="f1",
                  duration=3, caption=""):
    message = {
        "from": {"id": 1234},
        "chat": {"id": 1234},
        "message_id": message_id,
        "voice": {"file_id": file_id, "duration": duration},
    }
    if reply_to is not None:
        message["reply_to_message"] = {
            "message_id": reply_to, "caption": caption,
        }
    return message


def test_correct_voice_answer_counts_as_known(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    review = store.review_of("kapi")
    assert review["reps"] == 1
    assert review["last_result"] == "y"
    assert len(telegram.messages) == 1
    message = telegram.messages[0]
    assert message["reply_to"] == 700
    assert speech.PERFECT_TEXT in message["text"]
    assert "zählt als gewusst" in message["text"]
    assert telegram.captions and "✅ Doğru!" in telegram.captions[0]["caption"]
    assert telegram.captions[0]["message_id"] == row["message_id"]

    stats = store.stats(now)
    assert stats["voice_total"] == 1
    assert stats["voice_good"] == 1


def test_diacritic_slip_counts_but_shows_both(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    fake_stt.transcript = "kapi"
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    assert store.review_of("kapi")["reps"] == 1
    text = telegram.messages[0]["text"]
    assert speech.UNDERSTOOD_TEXT in text
    assert "Erwartet: kapı" in text
    assert "Gehört: kapi" in text


def test_wrong_voice_answer_does_not_touch_srs(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    fake_stt.transcript = "masa"
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    review = store.review_of("kapi")
    assert review["reps"] == 0
    assert review["last_result"] is None
    assert telegram.captions == []
    text = telegram.messages[0]["text"]
    assert speech.TRY_AGAIN_TEXT in text
    assert "Gehört: masa" in text

    stats = store.stats(now)
    assert stats["voice_total"] == 1
    assert stats["voice_good"] == 0
    assert stats["answered"] == 0


def test_voice_after_tap_only_gives_feedback(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    store.answer(row["id"], "n", now)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    review = store.review_of("kapi")
    assert review["reps"] == 0
    assert review["last_result"] == "n"
    assert telegram.captions == []
    text = telegram.messages[0]["text"]
    assert speech.PERFECT_TEXT in text
    assert "zählt als gewusst" not in text

    stats = store.stats(now)
    assert stats["voice_total"] == 1
    assert stats["voice_good"] == 1


def test_stale_voice_answer_is_not_counted(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    old = now - timedelta(days=3)
    delivery_id, _ = store.claim("kapi", "08:30", old.date(), "review", old)
    store.mark_sent(delivery_id, 77, old)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=77), now))

    assert store.review_of("kapi")["reps"] == 0
    assert "zu alt" in telegram.messages[0]["text"]


def test_voice_without_reply_gets_hint(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words, voice_message(), now))

    assert telegram.messages[0]["text"] == VOICE_HINT_TEXT
    assert telegram.file_ids == []
    assert fake_stt.calls == []


def test_voice_reply_to_bit_is_rejected(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    delivery_id, _ = store.claim("akkusativ", "bit", now.date(), "bit", now)
    store.mark_sent(delivery_id, 55, now)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=55), now))

    assert telegram.messages[0]["text"] == VOICE_BIT_TEXT
    assert fake_stt.calls == []


def test_too_long_voice_is_rejected(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"], duration=31),
                     now))

    assert telegram.messages[0]["text"] == VOICE_TOO_LONG_TEXT
    assert fake_stt.calls == []


def test_stt_failure_replies_gracefully(env, monkeypatch):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)

    def broken(path, model_name=None):
        raise speech.SpeechError("Modell fehlt")

    monkeypatch.setattr(speech, "transcribe", broken)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    assert telegram.messages[0]["text"] == speech.UNAVAILABLE_TEXT
    assert store.stats(now)["voice_total"] == 0
    assert store.review_of("kapi")["reps"] == 0


def test_download_failure_replies_gracefully(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    telegram = VoiceTelegram(fail_get=True)

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    assert telegram.messages[0]["text"] == speech.UNAVAILABLE_TEXT
    assert fake_stt.calls == []


def test_stt_disabled_replies_gracefully(env, fake_stt):
    store, cfg, words = env
    cfg.stt = False
    now = local_now(cfg)
    row = card_delivery(store, now)
    telegram = VoiceTelegram()

    run(handle_voice(telegram, store, cfg, words,
                     voice_message(reply_to=row["message_id"]), now))

    assert telegram.messages[0]["text"] == speech.UNAVAILABLE_TEXT
    assert telegram.file_ids == []


def test_audio_auto_answer_updates_via_handle_message(env, fake_stt):
    store, cfg, words = env
    now = local_now(cfg)
    row = card_delivery(store, now)
    telegram = VoiceTelegram()

    run(handle_message(telegram, store, cfg, words, BITS,
                       voice_message(reply_to=row["message_id"])))

    assert store.review_of("kapi")["reps"] == 1
    assert speech.PERFECT_TEXT in telegram.messages[0]["text"]
