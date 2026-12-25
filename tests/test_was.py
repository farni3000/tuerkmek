"""Hör-Nudge „Was war das?“: Abend-Slot, /was, 2er-Regel, eigener Zustand."""

import asyncio
import random
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from turkmek import hearing
from turkmek.bot import (
    handle_callback, handle_message, local_now, send_was, tick,
)
from turkmek.config import AUDIO_DIR, BITS_DIR, CARDS_DIR
from turkmek.content import load_words
from turkmek.grammar import load_bits
from turkmek.store import Store

MORNING = datetime(2026, 11, 6, 8, 30)   # Freitag
NOON = datetime(2026, 11, 6, 13, 0)
EVENING = datetime(2026, 11, 6, 20, 0)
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
            {"chat": chat_id, "path": path, "caption": caption,
             "reply_to": reply_to, "silent": disable_notification,
             "markup": reply_markup}
        )
        return {"message_id": 800 + len(self.voices)}

    async def send_message(self, chat_id, text, reply_markup=None,
                           reply_to=None):
        self.voices.append({"message": text, "chat": chat_id})
        return {"message_id": 900}


class CallbackTelegram:
    def __init__(self):
        self.answers = []
        self.captions = []

    async def answer_callback(self, callback_id, text=None):
        self.answers.append(text)

    async def edit_caption(self, chat_id, message_id, caption,
                           reply_markup=None):
        self.captions.append(
            {"chat": chat_id, "message_id": message_id, "caption": caption}
        )


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "test.db")
    words = {word["id"]: word for word in load_words()}
    store.sync_items(words.keys(), MORNING)
    store.sync_bits(BITS.keys(), MORNING)
    store.sync_was(words.keys(), MORNING)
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


def command_message(text):
    return {
        "from": {"id": 1234},
        "chat": {"id": 1234},
        "text": text,
    }


def was_query(delivery_id, index, now):
    return {
        "id": "cb-was",
        "from": {"id": 1234},
        "data": f"w:{delivery_id}:{index}",
        "message": {
            "message_id": 801,
            "chat": {"id": 1234},
            "caption": hearing.caption(),
        },
    }


def evening_delivery(store, cfg, words, item_id="kapi", now=EVENING):
    """Legt eine frische Hör-Lieferung direkt an."""
    delivery_id, _ = store.claim(item_id, "was", now.date(), "was", now)
    options, answer_index = hearing.build_options(words, item_id,
                                                  rng=random.Random(1))
    store.save_was_quiz(delivery_id, options, answer_index)
    store.mark_sent(delivery_id, 801, now)
    return store.delivery_by_id(delivery_id), options, answer_index


# ------------------------------------------------------------ Auswahl ----

def test_build_options_has_correct_word_and_same_pos():
    words = {word["id"]: word for word in load_words()}
    options, answer_index = hearing.build_options(
        words, "kapi", rng=random.Random(7)
    )
    assert len(options) == 3
    assert len(set(options)) == 3
    assert options[answer_index] == words["kapi"]["tr"]
    by_tr = {word["tr"]: word for word in words.values()}
    assert all(by_tr[option]["pos"] == "noun" for option in options)


def test_feedback_includes_translation_after_answer():
    options = ["kapı", "masa", "pencere"]
    correct = hearing.feedback(options, 0, 0, "die Tür")
    assert correct == f"{hearing.CORRECT_TEXT}\nkapı — die Tür"
    wrong = hearing.feedback(options, 0, 1, "die Tür")
    assert wrong == f"{hearing.WRONG_TEXT}\nDoğru: kapı — die Tür"
    assert hearing.feedback(options, 0, 0) == f"{hearing.CORRECT_TEXT}\nkapı"


def test_pick_was_rotates_and_excludes(env):
    store, cfg, words = env
    from turkmek import planner

    picked = planner.pick_was(store)
    assert picked in words
    assert planner.pick_was(store, exclude={picked}) != picked


# ------------------------------------------------------------- Versand ---

def test_evening_slot_sends_was_instead_of_card(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS, now=EVENING)) is True

    assert telegram.sent == []
    assert len(telegram.voices) == 1
    voice = telegram.voices[0]
    row = store.delivery("was", EVENING.date())
    assert row is not None
    assert row["kind"] == "was"
    assert row["status"] == "sent"
    assert voice["path"] == AUDIO_DIR / "was" / f"{row['item_id']}.ogg"
    assert voice["caption"] == hearing.caption()
    assert voice["silent"] is False
    buttons = voice["markup"]["inline_keyboard"][0]
    assert len(buttons) == 3
    assert buttons[0]["callback_data"].startswith(f"w:{row['id']}:")

    # Zweiter Tick im selben Fenster schickt weder Nudge noch Karte.
    assert run(tick(telegram, store, cfg, words, BITS, now=EVENING)) is False
    assert len(telegram.voices) == 1
    assert telegram.sent == []


def test_evening_falls_back_to_card_when_nothing_left(env):
    store, cfg, words = env
    store.conn.execute(
        "UPDATE was_reviews SET retired_at = '2026-01-01T00:00'"
    )
    store.conn.commit()
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS, now=EVENING)) is True

    assert len(telegram.sent) == 1
    assert store.delivery("was", EVENING.date()) is None
    assert store.delivery("20:00", EVENING.date())["status"] == "sent"


def test_evening_falls_back_when_clip_is_missing(env, tmp_path):
    store, cfg, words = env
    cfg.audio_dir = tmp_path / "keine-audios"
    telegram = FakeTelegram()

    assert run(tick(telegram, store, cfg, words, BITS, now=EVENING)) is True
    assert len(telegram.sent) == 1
    assert telegram.voices == []


def test_afternoon_still_sends_card_and_bit(env):
    store, cfg, words = env
    telegram = FakeTelegram()

    run(tick(telegram, store, cfg, words, BITS, now=NOON))

    assert len(telegram.sent) == 2
    assert store.delivery("was", NOON.date()) is None


# ------------------------------------------------------------ Antworten ---

def test_two_correct_in_row_retire_was_word(env):
    store, cfg, words = env
    now = local_now(cfg).replace(hour=20, minute=0, second=0, microsecond=0)
    row, options, answer_index = evening_delivery(store, cfg, words, now=now)
    telegram = CallbackTelegram()

    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row["id"], answer_index, now)))
    review = store.was_review_of("kapi")
    assert review["streak"] == 1
    assert review["retired_at"] is None
    assert review["last_result"] == "y"
    assert hearing.CORRECT_TEXT in telegram.answers[-1]
    assert hearing.CORRECT_TEXT in telegram.captions[-1]["caption"]
    assert "kapı — die Tür" in telegram.captions[-1]["caption"]

    # Zweite Lieferung (z. B. am nächsten Tag / per /was).
    later = now + timedelta(days=1)
    row2, options2, answer_index2 = evening_delivery(
        store, cfg, words, now=later
    )
    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row2["id"], answer_index2, later)))
    review = store.was_review_of("kapi")
    assert review["streak"] == 2
    assert review["retired_at"] is not None

    # Karten-Lernplan bleibt unberührt.
    card_review = store.review_of("kapi")
    assert card_review["reps"] == 0
    assert card_review["retired_at"] is None
    stats = store.stats(later)
    assert stats["answered"] == 0


def test_wrong_was_answer_resets_streak(env):
    store, cfg, words = env
    now = local_now(cfg).replace(hour=20, minute=0, second=0, microsecond=0)
    row, options, answer_index = evening_delivery(store, cfg, words, now=now)
    telegram = CallbackTelegram()
    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row["id"], answer_index, now)))

    later = now + timedelta(days=1)
    row2, options2, answer_index2 = evening_delivery(
        store, cfg, words, now=later
    )
    wrong = (answer_index2 + 1) % 3
    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row2["id"], wrong, later)))

    review = store.was_review_of("kapi")
    assert review["streak"] == 0
    assert review["retired_at"] is None
    assert hearing.WRONG_TEXT in telegram.captions[-1]["caption"]
    assert "Doğru: kapı — die Tür" in telegram.captions[-1]["caption"]


def test_was_callback_duplicate_and_stale(env):
    store, cfg, words = env
    now = local_now(cfg).replace(hour=20, minute=0, second=0, microsecond=0)
    row, options, answer_index = evening_delivery(store, cfg, words, now=now)
    telegram = CallbackTelegram()

    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row["id"], answer_index, now)))
    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(row["id"], answer_index, now)))
    assert telegram.answers[-1] == hearing.ALREADY_TEXT

    old = now - timedelta(days=3)
    old_row, _, old_answer = evening_delivery(store, cfg, words, now=old)
    run(handle_callback(telegram, store, cfg, BITS,
                        was_query(old_row["id"], old_answer, now)))
    assert telegram.answers[-1] == "⌛ Çok geç · zu alt"
    assert store.was_review_of("kapi")["streak"] == 1


# ------------------------------------------------------------- /was ------

def test_was_command_sends_immediately_and_works_during_pause(env):
    store, cfg, words = env
    store.set_setting("pause_until", "2099-01-01T00:00")
    telegram = FakeTelegram()

    run(handle_message(telegram, store, cfg, words, BITS,
                       command_message("/was")))

    assert len(telegram.voices) == 1
    assert telegram.voices[0]["path"].parent == AUDIO_DIR / "was"
    # Der Abend-Slot bleibt frei.
    today = local_now(cfg).date()
    assert store.delivery("was", today) is None
    assert store.was_today(today)


def test_was_command_skips_todays_scheduled_nudge(env):
    store, cfg, words = env
    telegram = FakeTelegram()
    now = local_now(cfg)
    evening = now.replace(hour=20, minute=0, second=0, microsecond=0)
    run(tick(telegram, store, cfg, words, BITS, now=evening))
    scheduled = store.delivery("was", evening.date())
    assert scheduled is not None

    run(send_was(telegram, store, cfg, words, 1234, evening.date(),
                 evening + timedelta(minutes=5), manual=True))
    ids = store.was_today(evening.date())
    assert len(ids) == 2
    assert scheduled["item_id"] in ids


def test_was_command_reports_when_nothing_left(env):
    store, cfg, words = env
    store.conn.execute(
        "UPDATE was_reviews SET retired_at = '2026-01-01T00:00'"
    )
    store.conn.commit()
    telegram = FakeTelegram()

    run(handle_message(telegram, store, cfg, words, BITS,
                       command_message("/was")))

    assert telegram.voices[-1]["message"] == hearing.NOTHING_TEXT
