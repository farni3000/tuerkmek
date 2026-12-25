"""Hör-Nudge „Was war das?“: Wort-Clip, drei Antworten, eigenes Tempo.

Die Nudge spielt nur das gesprochene Wort und lässt zwischen drei türkischen
Wörtern wählen. Die Distraktoren kommen möglichst aus derselben Wortart.
Ein Wort verschwindet nach zwei richtigen Antworten in Folge aus dem
Hör-Training – unabhängig vom Lernplan der Karten.
"""

from __future__ import annotations

import random

QUESTION_TEXT = "Was war das? · Bu neydi?"
CORRECT_TEXT = "✅ Doğru! · Richtig"
WRONG_TEXT = "❌ Yanlış · Falsch"
ALREADY_TEXT = "Zaten cevaplandı · schon beantwortet"
NOTHING_TEXT = "Nichts mehr übrig · hepsini anladın"


def caption(status=None):
    text = QUESTION_TEXT
    if status:
        text = f"{text}\n\n{status}"
    return text


def build_options(words, item_id, rng=None):
    """Wählt das richtige Wort plus zwei Distraktoren.

    Gibt (Optionen, richtiger Index) zurück oder None, wenn das Wort fehlt.
    Die Optionen sind die türkischen Wörter, der richtige Index zeigt auf
    `item_id`. Bevorzugt werden Wörter derselben Wortart.
    """
    correct = words.get(item_id)
    if correct is None:
        return None

    rng = rng or random
    same_pos = [
        other_id for other_id, word in words.items()
        if other_id != item_id and word.get("pos") == correct.get("pos")
    ]
    rest = [
        other_id for other_id, word in words.items()
        if other_id != item_id and word.get("pos") != correct.get("pos")
    ]
    pool = same_pos if len(same_pos) >= 2 else same_pos + rest
    if len(pool) < 2:
        return None

    distractors = rng.sample(pool, 2)
    order = [item_id] + distractors
    rng.shuffle(order)
    options = [words[option_id]["tr"] for option_id in order]
    return options, order.index(item_id)


def keyboard(delivery_id, options):
    return {
        "inline_keyboard": [[
            {
                "text": str(option),
                "callback_data": f"w:{delivery_id}:{index}",
            }
            for index, option in enumerate(options)
        ]]
    }


def parse_callback(data):
    """'w:42:1' -> (42, 1). Gibt None bei fremdem Format."""
    if not data or not data.startswith("w:"):
        return None
    parts = data.split(":")
    if len(parts) != 3:
        return None
    try:
        delivery_id = int(parts[1])
        index = int(parts[2])
    except ValueError:
        return None
    if index < 0:
        return None
    return delivery_id, index


def feedback(options, answer_index, chosen_index, translation=None):
    """Baut Toast/Caption nach einer Antwort.

    Die deutsche Übersetzung steht hinter dem richtigen Wort – erst nach der
    Antwort, damit die Frage die Lösung nicht verrät.
    """
    correct = options[answer_index]
    shown = f"{correct} — {translation}" if translation else correct
    if chosen_index == answer_index:
        return f"{CORRECT_TEXT}\n{shown}"
    return f"{WRONG_TEXT}\nDoğru: {shown}"
