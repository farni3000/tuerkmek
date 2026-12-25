"""Long-Polling-Bot mit eingebautem Scheduler.

    python -m turkmek.bot           # Polling + Scheduler
    python -m turkmek.bot --once    # ein Tick, z.B. für cron

Zwei asyncio-Tasks: einer holt Updates, einer prüft alle 20 Sekunden, ob ein
Slot fällig ist. Kein offener Port, kein HTTPS nötig.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import cards, grammar, hearing, planner, speech
from .config import load_config, parse_slots
from .content import load_words
from .grammar import load_bits
from .store import Store, ts
from .telegram import Telegram, TelegramError

log = logging.getLogger("turkmek.bot")

TICK_SECONDS = 20
MAX_ATTEMPTS = 3
MAX_VOICE_SECONDS = 30

VOICE_HINT_TEXT = (
    "Antworte auf eine Karte mit einer Sprachnachricht · "
    "Kartı yanıtlayıp sesli oku"
)
VOICE_TOO_LONG_TEXT = "Sprachnachricht zu lang (max. 30 s) · çok uzun"
VOICE_BIT_TEXT = "Nur Vokabelkarten · sadece kelime kartları"

HELP_TEXT = (
    "Kommandos · Komutlar\n\n"
    "/next – sofort eine Karte · hemen bir kart\n"
    "/bit – sofort ein Grammatik-Bit · hemen bir bit\n"
    "/was – sofort ein Hör-Beispiel · hemen dinle\n"
    "/heute – was heute noch kommt · bugün\n"
    "/stats – Serie, Quote, Fällige · istatistik\n"
    "/pause 7 – Pause in Tagen (ohne Zahl: 1)\n"
    "/resume – weiter · devam\n"
    "/zeit 08:30 13:00 20:00 – Zeiten ändern\n"
    "/audio an|aus – Sprachnachricht zur Karte · ses\n"
    "Karte per Reply mit Sprachnachricht beantworten · kartı sesle yanıtla\n"
    "/hilfe – diese Liste · yardım"
)


# ------------------------------------------------------------------ Zeit --

def local_now(cfg):
    return datetime.now(ZoneInfo(cfg.tz)).replace(tzinfo=None)


def current_slots(store, cfg):
    raw = store.get_setting("slots")
    parsed = parse_slots(raw) if raw else []
    return parsed or cfg.slots


def is_paused(store, now):
    until = store.get_setting("pause_until")
    return bool(until) and until > ts(now)


def audio_enabled(store, cfg):
    raw = store.get_setting("audio")
    if raw is None:
        return bool(getattr(cfg, "audio", True))
    return raw in {"1", "true", "an", "on"}


async def send_matching_audio(tg, store, cfg, chat_id, path, reply_to):
    """Voice Note zur Karte – nie kritisch für die Zustellung."""
    if not audio_enabled(store, cfg):
        return False
    if not path.exists():
        log.debug("Audio fehlt: %s", path)
        return False
    try:
        await tg.send_voice(
            chat_id, path, reply_to=reply_to, disable_notification=True
        )
    except TelegramError as exc:
        log.warning("Voice Note fehlgeschlagen (%s): %s", path.name, exc)
        return False
    return True


# --------------------------------------------------------------- Versand --

async def deliver(tg, store, cfg, words, chat_id, picked, slot, day, now):
    word = words.get(picked.item_id)
    if word is None:
        log.warning("Wort %s fehlt in words.yaml", picked.item_id)
        return False

    card_path = cfg.cards_dir / f"{picked.item_id}.jpg"
    if not card_path.exists():
        log.error("Karte fehlt: %s", card_path)
        return False

    delivery_id, fresh = store.claim(picked.item_id, slot, day, picked.kind, now)
    if delivery_id is None:
        return False

    row = store.delivery_by_id(delivery_id)
    if not fresh and row["status"] == "sent":
        return False
    if row["attempts"] >= MAX_ATTEMPTS:
        log.warning("Slot %s gibt nach %d Versuchen auf", slot, MAX_ATTEMPTS)
        return False

    try:
        message = await tg.send_photo(
            chat_id,
            card_path,
            cards.caption(word),
            cards.keyboard(delivery_id, picked.kind),
        )
    except TelegramError as exc:
        log.error("Versand %s fehlgeschlagen: %s", picked.item_id, exc)
        store.mark_failed(delivery_id)
        return False

    store.mark_sent(delivery_id, message["message_id"], now)
    log.info("Karte %s (%s) um %s", picked.item_id, picked.kind, slot)
    await send_matching_audio(
        tg, store, cfg, chat_id,
        cfg.audio_dir / "words" / f"{picked.item_id}.ogg",
        message["message_id"],
    )
    return True


async def send_slot(tg, store, cfg, words, label, day, now, chat_id):
    row = store.delivery(label, day)
    if row:
        if row["status"] == "sent" or row["attempts"] >= MAX_ATTEMPTS:
            return False
        picked = planner.Pick(row["item_id"], row["kind"])
    else:
        picked = planner.pick(store, now, day)
        if picked is None:
            log.warning("Slot %s: nichts mehr übrig", label)
            return False

    return await deliver(tg, store, cfg, words, chat_id, picked, label, day, now)


async def send_bit(tg, store, cfg, bits, chat_id, day, now, manual=False):
    """Verschickt ein Grammatik-Bit.

    Automatisch höchstens eines pro Tag über den Slot "bit". Manuell (über
    /bit) mit einem eigenen Slot, damit der Tages-Slot frei bleibt.
    """
    if manual:
        bit_id = planner.pick_bit(store, now, exclude=store.bits_today(day))
        if bit_id is None:
            return False
        slot = f"bit-manuell-{now:%H%M%S%f}"
    else:
        row = store.delivery("bit", day)
        if row:
            if row["status"] == "sent" or row["attempts"] >= MAX_ATTEMPTS:
                return False
            bit_id = row["item_id"]
        else:
            bit_id = planner.pick_bit(store, now, exclude=store.bits_today(day))
            if bit_id is None:
                return False
        slot = "bit"

    bit = bits.get(bit_id)
    if bit is None:
        log.warning("Bit %s fehlt in grammar.yaml", bit_id)
        return False

    bit_path = cfg.bits_dir / f"{bit['icon']}.jpg"
    if not bit_path.exists():
        log.error("Bit-Icon fehlt: %s", bit_path)
        return False

    delivery_id, fresh = store.claim(bit_id, slot, day, "bit", now)
    if delivery_id is None:
        return False

    row = store.delivery_by_id(delivery_id)
    if not fresh and row["status"] == "sent":
        return False
    if row["attempts"] >= MAX_ATTEMPTS:
        log.warning("Bit %s gibt nach %d Versuchen auf", bit_id, MAX_ATTEMPTS)
        return False

    try:
        message = await tg.send_photo(
            chat_id,
            bit_path,
            grammar.caption(bit),
            grammar.keyboard(delivery_id, bit),
        )
    except TelegramError as exc:
        log.error("Bit-Versand %s fehlgeschlagen: %s", bit_id, exc)
        store.mark_failed(delivery_id)
        return False

    store.mark_sent(delivery_id, message["message_id"], now)
    log.info("Bit %s%s um %s", bit_id, " (manuell)" if manual else "",
             now.strftime("%H:%M"))
    await send_matching_audio(
        tg, store, cfg, chat_id,
        cfg.audio_dir / "bits" / f"{bit_id}.ogg",
        message["message_id"],
    )
    return True


async def send_was(tg, store, cfg, words, chat_id, day, now, manual=False):
    """Verschickt eine Hör-Nudge „Was war das?“.

    Automatisch über den Slot "was" (höchstens eine pro Tag). Manuell (über
    /was) mit eigenem Slot, damit der Abend-Slot frei bleibt.
    """
    if manual:
        item_id = planner.pick_was(store, exclude=store.was_today(day))
        if item_id is None:
            return False
        slot = f"was-manuell-{now:%H%M%S%f}"
    else:
        row = store.delivery("was", day)
        if row:
            if row["status"] == "sent" or row["attempts"] >= MAX_ATTEMPTS:
                return False
            item_id = row["item_id"]
        else:
            item_id = planner.pick_was(store, exclude=store.was_today(day))
            if item_id is None:
                return False
        slot = "was"

    word = words.get(item_id)
    if word is None:
        log.warning("Hör-Wort %s fehlt in words.yaml", item_id)
        return False

    clip_path = cfg.audio_dir / "was" / f"{item_id}.ogg"
    if not clip_path.exists():
        log.error("Hör-Clip fehlt: %s", clip_path)
        return False

    delivery_id, fresh = store.claim(item_id, slot, day, "was", now)
    if delivery_id is None:
        return False

    row = store.delivery_by_id(delivery_id)
    if not fresh and row["status"] == "sent":
        return False
    if row["attempts"] >= MAX_ATTEMPTS:
        log.warning("Hör-Wort %s gibt nach %d Versuchen auf",
                    item_id, MAX_ATTEMPTS)
        return False

    quiz = store.was_quiz(delivery_id)
    if quiz is None:
        built = hearing.build_options(words, item_id)
        if built is None:
            log.warning("Keine Antwortoptionen für %s", item_id)
            store.mark_failed(delivery_id)
            return False
        options, answer_index = built
        store.save_was_quiz(delivery_id, options, answer_index)
    else:
        options, _answer_index = quiz

    try:
        message = await tg.send_voice(
            chat_id,
            clip_path,
            caption=hearing.caption(),
            reply_markup=hearing.keyboard(delivery_id, options),
        )
    except TelegramError as exc:
        log.error("Hör-Versand %s fehlgeschlagen: %s", item_id, exc)
        store.mark_failed(delivery_id)
        return False

    store.mark_sent(delivery_id, message["message_id"], now)
    log.info("Hör-Wort %s%s um %s", item_id, " (manuell)" if manual else "",
             now.strftime("%H:%M"))
    return True


async def tick(tg, store, cfg, words, bits, now=None):
    """Prüft, ob gerade ein Slot dran ist, und schickt höchstens eine Karte
    plus das Bit des Tages."""
    now = now or local_now(cfg)

    if is_paused(store, now):
        return False

    day = now.date()
    if cfg.weekend_off and day.weekday() >= 5:
        return False

    chat_id = store.get_setting("chat_id")
    if not chat_id:
        return False

    slots = current_slots(store, cfg)
    if not slots:
        return False
    sent = False
    evening_slot = slots[-1]

    for slot in slots:
        start = datetime.combine(day, slot)
        if not (start <= now < start + timedelta(minutes=cfg.slot_window)):
            continue
        if slot == evening_slot:
            sent = await send_was(
                tg, store, cfg, words, int(chat_id), day, now
            )
            if not sent:
                row = store.delivery("was", day)
                exhausted = (
                    row is not None
                    and row["status"] != "sent"
                    and row["attempts"] >= MAX_ATTEMPTS
                )
                if row is None or exhausted:
                    sent = await send_slot(
                        tg, store, cfg, words, slot.strftime("%H:%M"),
                        day, now, int(chat_id),
                    )
        else:
            sent = await send_slot(
                tg, store, cfg, words, slot.strftime("%H:%M"), day, now,
                int(chat_id),
            )
        break

    # Das Bit hängt am zweiten Slot des Tages. Es wird auch dann geschickt,
    # wenn die Karte dort schon raus ist oder gerade nicht mehr übrig war.
    bit_slot = slots[1] if len(slots) > 1 else slots[0]
    start = datetime.combine(day, bit_slot)
    if start <= now < start + timedelta(minutes=cfg.slot_window):
        sent = await send_bit(
            tg, store, cfg, bits, int(chat_id), day, now
        ) or sent

    return sent


# ------------------------------------------------------------------ Loops --

async def tick_loop(tg, store, cfg, words, bits):
    while True:
        try:
            await tick(tg, store, cfg, words, bits)
        except Exception:
            log.exception("Tick fehlgeschlagen")
        await asyncio.sleep(TICK_SECONDS)


async def poll_loop(tg, store, cfg, words, bits):
    offset = 0
    while True:
        try:
            updates = await tg.get_updates(offset)
        except TelegramError as exc:
            log.warning("Polling: %s", exc)
            await asyncio.sleep(5)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            try:
                await handle_update(tg, store, cfg, words, bits, update)
            except Exception:
                log.exception("Update %s fehlgeschlagen", update["update_id"])


# --------------------------------------------------------------- Routing ---

def ensure_allowed(store, user_id):
    """Der erste Nutzer wird automatisch Eigentümer, alle anderen fliegen raus."""
    ids = store.allowed_ids()
    if not ids:
        store.add_allowed(user_id)
        log.info("Erster Nutzer registriert: %s", user_id)
        return True
    return user_id in ids


async def handle_update(tg, store, cfg, words, bits, update):
    if "callback_query" in update:
        await handle_callback(tg, store, cfg, bits, update["callback_query"],
                              words=words)
    elif "message" in update:
        await handle_message(tg, store, cfg, words, bits, update["message"])


async def handle_message(tg, store, cfg, words, bits, message):
    user = message.get("from") or {}
    user_id = user.get("id")
    chat_id = (message.get("chat") or {}).get("id")
    if not user_id or not chat_id or not ensure_allowed(store, user_id):
        return

    store.set_setting("chat_id", str(chat_id))

    now = local_now(cfg)
    if message.get("voice"):
        await handle_voice(tg, store, cfg, words, message, now)
        return

    text = (message.get("text") or "").strip()
    if not text.startswith("/"):
        return

    command = text.split()[0][1:].split("@")[0].lower()
    args = text.split()[1:]

    if command == "start":
        slots = " · ".join(s.strftime("%H:%M") for s in current_slots(store, cfg))
        await tg.send_message(
            chat_id,
            "Merhaba! 👋\n"
            f"Dreimal am Tag kommt eine Karte: {slots}.\n"
            "Einmal am Tag kommt ein Grammatik-Bit.\n"
            "Hazır mısın? · Bist du bereit?\n\n" + HELP_TEXT,
        )

    elif command in {"hilfe", "help"}:
        await tg.send_message(chat_id, HELP_TEXT)

    elif command == "heute":
        slots = current_slots(store, cfg)
        remaining = [s.strftime("%H:%M") for s in slots
                     if datetime.combine(now.date(), s) > now]
        stats = store.stats(now)
        kommt = ", ".join(remaining) if remaining else "nichts mehr · bugün bitti"
        await tg.send_message(
            chat_id,
            f"Bugün · Heute noch: {kommt}\n"
            f"Fällig: {stats['due']} · Serie: {stats['streak']} Tage",
        )

    elif command == "stats":
        stats = store.stats(now)
        voice_line = ""
        if stats["voice_total"]:
            voice_line = (
                f"\n🎤 Verstanden: {stats['voice_good']}/"
                f"{stats['voice_total']}"
            )
        await tg.send_message(
            chat_id,
            f"🔥 Seri · Serie: {stats['streak']} Tage\n"
            f"🎓 Gelernt: {stats['retired']}\n"
            f"📚 Fällig: {stats['due']} von {stats['total']}\n"
            f"✅ Doğru: {stats['accuracy'] * 100:.0f} % "
            f"({stats['answered']} Antworten)"
            f"{voice_line}",
        )

    elif command == "next":
        picked = planner.pick(store, now, now.date())
        if picked is None:
            await tg.send_message(chat_id, "Nichts mehr übrig · bugün bitti")
            return
        await deliver(tg, store, cfg, words, chat_id, picked,
                      f"manuell-{now:%H%M%S}", now.date(), now)

    elif command == "bit":
        sent = await send_bit(
            tg, store, cfg, bits, chat_id, now.date(), now, manual=True
        )
        if not sent:
            await tg.send_message(chat_id, "Kein Bit verfügbar · bit yok")

    elif command == "was":
        sent = await send_was(
            tg, store, cfg, words, chat_id, now.date(), now, manual=True
        )
        if not sent:
            await tg.send_message(chat_id, hearing.NOTHING_TEXT)

    elif command == "pause":
        days = int(args[0]) if args and args[0].isdigit() else 1
        until = now + timedelta(days=days)
        store.set_setting("pause_until", ts(until))
        await tg.send_message(
            chat_id, f"Mola · Pause bis {until:%d.%m. %H:%M}"
        )

    elif command == "resume":
        store.set_setting("pause_until", "")
        await tg.send_message(chat_id, "Devam · weiter geht's")

    elif command == "zeit":
        slots = parse_slots(" ".join(args).replace(" ", ","))
        if not slots:
            await tg.send_message(
                chat_id, "Format: /zeit 08:30 13:00 20:00"
            )
            return
        store.set_setting("slots", ",".join(s.strftime("%H:%M") for s in slots))
        await tg.send_message(
            chat_id,
            "Yeni saatler · neue Zeiten: "
            + " · ".join(s.strftime("%H:%M") for s in slots),
        )

    elif command == "audio":
        arg = args[0].lower() if args else ""
        if arg in {"an", "on", "1", "aç", "ac"}:
            store.set_setting("audio", "1")
            await tg.send_message(chat_id, "Ses açık · Audio an")
        elif arg in {"aus", "off", "0", "kapat"}:
            store.set_setting("audio", "0")
            await tg.send_message(chat_id, "Ses kapalı · Audio aus")
        else:
            state = "an" if audio_enabled(store, cfg) else "aus"
            await tg.send_message(chat_id, f"Audio ist {state}.\n"
                                           "/audio an|aus")

    else:
        await tg.send_message(chat_id, "Anlamadım · verstehe ich nicht.\n\n"
                                       + HELP_TEXT)


async def handle_voice(tg, store, cfg, words, message, now):
    """Wertet eine Sprachantwort auf eine Karte aus.

    Zählt nur, wenn die Karte noch offen und frisch ist – genau wie ein Tap.
    Ein unklarer Versuch ändert nie den Lernplan, die Buttons bleiben.
    """
    user_id = (message.get("from") or {}).get("id")
    chat_id = (message.get("chat") or {}).get("id")
    if not user_id or not chat_id or not ensure_allowed(store, user_id):
        return

    async def reply(text):
        try:
            await tg.send_message(chat_id, text,
                                  reply_to=message.get("message_id"))
        except TelegramError as exc:
            log.warning("Antwort auf Sprachnachricht fehlgeschlagen: %s", exc)

    voice = message.get("voice") or {}
    duration = voice.get("duration") or 0
    if duration > MAX_VOICE_SECONDS:
        await reply(VOICE_TOO_LONG_TEXT)
        return

    target = (message.get("reply_to_message") or {})
    target_message_id = target.get("message_id")
    if not target_message_id:
        await reply(VOICE_HINT_TEXT)
        return

    row = store.delivery_by_message_id(target_message_id)
    if row is None:
        await reply(VOICE_HINT_TEXT)
        return
    if row["kind"] == "bit":
        await reply(VOICE_BIT_TEXT)
        return

    word = words.get(row["item_id"])
    if word is None:
        await reply(VOICE_HINT_TEXT)
        return

    if not getattr(cfg, "stt", True):
        await reply(speech.UNAVAILABLE_TEXT)
        return

    file_id = voice.get("file_id")
    if not file_id:
        await reply(speech.NOTHING_HEARD_TEXT)
        return

    try:
        file_path = await tg.get_file(file_id)
        audio = await tg.download_file(file_path)
    except TelegramError as exc:
        log.warning("Sprachnachricht konnte nicht geladen werden: %s", exc)
        await reply(speech.UNAVAILABLE_TEXT)
        return

    with tempfile.TemporaryDirectory(dir=cfg.db_path.parent
                                      if getattr(cfg, "db_path", None)
                                      else None) as tmp:
        clip = Path(tmp) / "voice.ogg"
        clip.write_bytes(audio)
        try:
            transcript = await asyncio.to_thread(
                speech.transcribe, clip, getattr(cfg, "stt_model", None)
            )
        except speech.SpeechError as exc:
            log.warning("Spracherkennung fehlgeschlagen: %s", exc)
            await reply(speech.UNAVAILABLE_TEXT)
            return

    result = speech.evaluate(word, transcript)
    answer_status = None
    if result.understood:
        _, answer_status = store.answer(row["id"], "y", now)
        if answer_status == "ok":
            caption = target.get("caption") or cards.caption(word)
            if cards.STATUS["y"] not in caption:
                caption = f"{caption}\n\n{cards.STATUS['y']}"
            await tg.edit_caption(chat_id, row["message_id"], caption)

    store.record_voice_attempt(
        row["id"], row["item_id"], transcript, result.status,
        result.distance, answer_status == "ok", now,
    )
    log.info("Sprachantwort %s: %r -> %s%s", row["item_id"], transcript,
             result.status,
             " (zählt)" if answer_status == "ok" else "")
    await reply(speech.feedback(result, answer_status))


async def handle_callback(tg, store, cfg, bits, query, words=None):
    user_id = (query.get("from") or {}).get("id")
    if not user_id or not ensure_allowed(store, user_id):
        await tg.answer_callback(query["id"])
        return

    data = query.get("data")
    if data and data.startswith("g:"):
        await handle_bit_callback(tg, store, cfg, bits, query)
        return
    if data and data.startswith("w:"):
        await handle_was_callback(tg, store, cfg, query, words=words)
        return

    parsed = cards.parse_callback(data)
    if not parsed:
        await tg.answer_callback(query["id"])
        return

    delivery_id, result = parsed
    item_id, status = store.answer(delivery_id, result, local_now(cfg))

    if status == "ok":
        await tg.answer_callback(query["id"], cards.STATUS[result])
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id and message.get("message_id"):
            caption = message.get("caption") or ""
            if cards.STATUS[result] not in caption:
                await tg.edit_caption(
                    chat_id, message["message_id"],
                    f"{caption}\n\n{cards.STATUS[result]}",
                )
    elif status == "duplicate":
        log.info("Doppeltap auf Lieferung %s (%s) ignoriert",
                 delivery_id, result)
        await tg.answer_callback(
            query["id"], "Zaten cevaplandı · schon beantwortet"
        )
    elif status == "stale":
        log.info("Alte Lieferung %s (%s) abgelehnt", delivery_id, result)
        await tg.answer_callback(query["id"], cards.STALE_TEXT)
    else:
        await tg.answer_callback(query["id"])


def _bit_id(store, delivery_id):
    row = store.delivery_by_id(delivery_id)
    if row is None or row["kind"] != "bit":
        return None
    return row["item_id"]


async def _announce_retired(tg, bits, chat_id, message, bit_id):
    """Entfernt die Buttons und hängt die Bestätigung an die Caption."""
    if not chat_id or not message.get("message_id"):
        return
    bit = bits.get(bit_id)
    caption = message.get("caption") or ""
    if not caption and bit:
        caption = grammar.caption(bit)
    if grammar.RETIRED_TEXT in caption:
        return
    caption = (f"{caption}\n\n{grammar.RETIRED_TEXT}"
               if caption else grammar.RETIRED_TEXT)
    await tg.edit_caption(chat_id, message["message_id"], caption)


async def handle_was_callback(tg, store, cfg, query, words=None):
    parsed = hearing.parse_callback(query.get("data"))
    if not parsed:
        await tg.answer_callback(query["id"])
        return

    delivery_id, chosen_index = parsed
    now = local_now(cfg)
    item_id, correct, status = store.answer_was(delivery_id, chosen_index, now)
    message = query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")

    if status == "ok":
        quiz = store.was_quiz(delivery_id)
        if quiz is None:
            await tg.answer_callback(query["id"])
            return
        options, answer_index = quiz
        if words is None:
            words = {word["id"]: word for word in load_words()}
        word = words.get(item_id) or {}
        feedback = hearing.feedback(
            options, answer_index, chosen_index, word.get("de")
        )
        await tg.answer_callback(query["id"], feedback.splitlines()[0])
        if chat_id and message.get("message_id"):
            await tg.edit_caption(
                chat_id, message["message_id"], hearing.caption(feedback)
            )
        log.info("Hör-Antwort %s: %s", item_id,
                 "richtig" if correct else "falsch")
    elif status == "duplicate":
        await tg.answer_callback(query["id"], hearing.ALREADY_TEXT)
    elif status == "stale":
        await tg.answer_callback(query["id"], cards.STALE_TEXT)
    else:
        await tg.answer_callback(query["id"])


async def handle_bit_callback(tg, store, cfg, bits, query):
    parsed = grammar.parse_callback(query.get("data"))
    if not parsed:
        await tg.answer_callback(query["id"])
        return

    delivery_id, action = parsed
    now = local_now(cfg)
    message = query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    bit_id = _bit_id(store, delivery_id)

    if action == "x":
        retired_id, status = store.retire_bit(delivery_id, now)
        if status == "ok":
            await tg.answer_callback(query["id"], grammar.RETIRED_TEXT)
            await _announce_retired(
                tg, bits, chat_id, message, retired_id or bit_id
            )
        elif status == "duplicate":
            await tg.answer_callback(query["id"], grammar.ALREADY_TEXT)
            await _announce_retired(tg, bits, chat_id, message, bit_id)
        else:
            await tg.answer_callback(query["id"])
        return

    bit = bits.get(bit_id)
    if bit is None or action >= len(bit["options"]):
        await tg.answer_callback(query["id"])
        return

    feedback_text, result = grammar.feedback(bit, action)
    _, status = store.answer_bit(delivery_id, result, now)

    if status == "ok":
        await tg.answer_callback(query["id"], feedback_text.splitlines()[0])
        if chat_id and message.get("message_id"):
            await tg.edit_caption(
                chat_id,
                message["message_id"],
                grammar.caption(bit, feedback_text),
                grammar.retire_keyboard(delivery_id),
            )
    elif status == "duplicate":
        await tg.answer_callback(query["id"], grammar.ALREADY_TEXT)
    elif status == "stale":
        await tg.answer_callback(query["id"], cards.STALE_TEXT)
    else:
        await tg.answer_callback(query["id"])


# ------------------------------------------------------------------ Start --

def setup_logging(cfg):
    cfg.log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(cfg.log_path),
        ],
    )
    # httpx loggt sonst jede Request-URL – inklusive Bot-Token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def run(once=False):
    cfg = load_config()
    if not cfg.token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN fehlt.\n"
            "  cp .env.example .env\n"
            "und den Token von @BotFather eintragen."
        )

    setup_logging(cfg)

    words = {word["id"]: word for word in load_words()}
    bits = {bit["id"]: bit for bit in load_bits()}
    store = Store(cfg.db_path)
    now = local_now(cfg)
    added = store.sync_items(words.keys(), now)
    added_bits = store.sync_bits(bits.keys(), now)
    added_was = store.sync_was(words.keys(), now)
    for user_id in cfg.seed_ids:
        store.add_allowed(user_id)
    if added:
        log.info("%d neue Wörter aufgenommen", added)
    if added_bits:
        log.info("%d neue Grammatik-Bits aufgenommen", added_bits)
    if added_was:
        log.info("%d neue Hör-Wörter aufgenommen", added_was)

    telegram = Telegram(cfg.token)
    log.info(
        "Türkmek läuft · %s · Slots %s",
        cfg.tz,
        " · ".join(cfg.slot_labels),
    )

    try:
        if once:
            await tick(telegram, store, cfg, words, bits)
            return
        await asyncio.gather(
            poll_loop(telegram, store, cfg, words, bits),
            tick_loop(telegram, store, cfg, words, bits),
        )
    finally:
        await telegram.close()
        store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Türkmek Telegram-Bot")
    parser.add_argument("--once", action="store_true",
                        help="nur einen Versand-Tick ausführen")
    args = parser.parse_args(argv)

    try:
        asyncio.run(run(once=args.once))
    except KeyboardInterrupt:
        print("\nGörüşürüz · bis später")


if __name__ == "__main__":
    main()
