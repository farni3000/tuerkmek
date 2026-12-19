"""Lokale Spracherkennung und Vergleich für Sprachantworten.

Aufgenommen wird per Telegram-Voice-Note (OGG/Opus). Transkribiert wird
lokal mit faster-whisper (Modell standardmäßig `small`, einmalig nach
data/models/whisper geladen, danach offline). Verglichen wird das Transkript
mit dem Wort oder dem Beispielsatz der Karte – kein Phonem-Scoring, sondern
die Frage: Würde ein Türke das verstehen?

Stufen:
    tam      – exakt (inklusive ı/i, ş/s, ğ/g …)
    anlaşıldı – ohne Diakritika gleich oder genau ein Tippfehler
    olmadı   – sonst
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass

from .config import DATA_DIR

log = logging.getLogger(__name__)

MODEL_DIR = DATA_DIR / "models" / "whisper"
DEFAULT_MODEL = "small"

EXACT = "tam"
CLOSE = "anlaşıldı"
MISS = "olmadı"
UNDERSTOOD = {EXACT, CLOSE}

PERFECT_TEXT = "✅ Tam! · Perfekt!"
UNDERSTOOD_TEXT = "✅ Anlaşıldı · Verstanden"
TRY_AGAIN_TEXT = "🔁 Tekrar dene · Nochmal"
NOTHING_HEARD_TEXT = "🤔 Ich habe nichts gehört · bir şey duyamadım"
UNAVAILABLE_TEXT = "🎤 Spracherkennung nicht verfügbar · şu an kullanılamıyor"


class SpeechError(RuntimeError):
    pass


# ------------------------------------------------------------- Erkennung --

_model = None
_model_name = None
_model_lock = threading.Lock()


def _get_model(name=None):
    global _model, _model_name
    name = name or DEFAULT_MODEL
    with _model_lock:
        if _model is not None and _model_name == name:
            return _model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise SpeechError(
                "faster-whisper fehlt – pip install -r requirements.txt"
            ) from exc

        log.info("Lade Whisper-Modell %s (lokal, CPU)", name)
        try:
            model = WhisperModel(
                name,
                device="cpu",
                compute_type="int8",
                download_root=str(MODEL_DIR),
            )
        except Exception as exc:
            raise SpeechError(f"Whisper-Modell {name}: {exc}") from exc
        _model = model
        _model_name = name
        return model


def transcribe(path, model_name=None):
    """Audio-Datei -> türkischer Text. Wirft SpeechError bei Problemen."""
    model = _get_model(model_name)
    try:
        segments, _info = model.transcribe(
            str(path),
            language="tr",
            beam_size=5,
            temperature=0.0,
            condition_on_previous_text=False,
            # Kurze Einzelwörter würden von einer VAD gern verschluckt.
            vad_filter=False,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
    except Exception as exc:
        raise SpeechError(f"Transkription fehlgeschlagen: {exc}") from exc


def reset_model_cache():
    """Nur für Tests: erzwungenes Neuladen."""
    global _model, _model_name
    with _model_lock:
        _model = None
        _model_name = None


# ------------------------------------------------------------- Vergleich --

# Türkisches Lowercase: I wird ı (nicht i), İ wird i.
_TURKISH_LOWER = str.maketrans({
    "İ": "i", "I": "ı",
    "Ş": "ş", "Ğ": "ğ", "Ç": "ç", "Ö": "ö", "Ü": "ü",
    "Â": "â", "Î": "î", "Û": "û",
})
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_FOLD = str.maketrans({
    "ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u",
    "â": "a", "î": "i", "û": "u",
})


def normalize(text, fold=False):
    """Kleinschreibung (türkisch), Satzzeichen weg, Leerraum normalisieren."""
    text = (text or "").strip().translate(_TURKISH_LOWER).lower()
    text = _PUNCT.sub(" ", text)
    text = " ".join(text.split())
    if fold:
        text = text.translate(_FOLD)
    return text


def levenshtein(a, b):
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i]
        for j, char_b in enumerate(b, 1):
            cost = 0 if char_a == char_b else 1
            current.append(min(
                previous[j] + 1,          # löschen
                current[j - 1] + 1,       # einfügen
                previous[j - 1] + cost,   # ersetzen
            ))
        previous = current
    return previous[-1]


def _allowed_distance(loose_expected):
    """Wie viel Tippfehler darf eine Übereinstimmung kosten?"""
    if " " in loose_expected:
        return 1 if len(loose_expected) < 10 else max(1, len(loose_expected) // 10)
    if len(loose_expected) >= 5:
        return 1
    return 0


@dataclass(frozen=True)
class Result:
    status: str
    heard: str
    expected: str
    target: str
    distance: int

    @property
    def understood(self):
        return self.status in UNDERSTOOD


def _contains_tokens(heard_tokens, expected_tokens):
    """Steckt die erwartete Wortfolge zusammenhängend im Transkript?

    Fängt Vorlauf- oder Füllwörter ab („Hıh, su içiyorum“), ohne einzelne
    Wörter in anderen Wörtern zu treffen („ev“ in „evet“ zählt nicht).
    """
    size = len(expected_tokens)
    if not size or size > len(heard_tokens):
        return False
    return any(
        heard_tokens[i:i + size] == expected_tokens
        for i in range(len(heard_tokens) - size + 1)
    )


def _compare_one(expected, target, transcript):
    strict_expected = normalize(expected)
    loose_expected = normalize(expected, fold=True)
    strict_heard = normalize(transcript)
    loose_heard = normalize(transcript, fold=True)

    if not loose_heard:
        return Result(MISS, transcript.strip(), expected, target,
                      len(loose_expected))

    if strict_heard == strict_expected:
        return Result(EXACT, transcript.strip(), expected, target, 0)
    if _contains_tokens(strict_heard.split(), strict_expected.split()):
        return Result(EXACT, transcript.strip(), expected, target, 0)

    if loose_heard == loose_expected:
        return Result(CLOSE, transcript.strip(), expected, target, 0)
    if _contains_tokens(loose_heard.split(), loose_expected.split()):
        return Result(CLOSE, transcript.strip(), expected, target, 0)

    distance = levenshtein(loose_heard, loose_expected)
    if distance <= _allowed_distance(loose_expected):
        return Result(CLOSE, transcript.strip(), expected, target, distance)

    return Result(MISS, transcript.strip(), expected, target, distance)


def evaluate(word, transcript):
    """Bewertet eine Sprachantwort gegen Wort und Beispielsatz der Karte.

    Der ganze Clip („kapı. Kapıyı kapatır mısın?“) wird auch akzeptiert –
    man darf die Sprachnachricht einfach komplett nachsprechen.
    """
    candidates = [
        (f"{word['tr']}. {word['example']['tr']}", "both"),
        (word["example"]["tr"], "sentence"),
        (word["tr"], "word"),
    ]
    results = [_compare_one(text, target, transcript)
               for text, target in candidates]
    rank = {EXACT: 2, CLOSE: 1, MISS: 0}
    best = results[0]
    for result in results[1:]:
        if (rank[result.status], -result.distance) > \
                (rank[best.status], -best.distance):
            best = result
    return best


# -------------------------------------------------------------- Feedback --

def feedback(result, answer_status=None):
    """Baut die Antwort auf die Sprachnachricht (türkisch führt)."""
    if result.status == EXACT:
        lines = [PERFECT_TEXT, result.expected]
    elif result.status == CLOSE:
        lines = [UNDERSTOOD_TEXT, f"Erwartet: {result.expected}",
                 f"Gehört: {result.heard}"]
    elif not normalize(result.heard):
        lines = [NOTHING_HEARD_TEXT, f"Erwartet: {result.expected}",
                 TRY_AGAIN_TEXT]
    else:
        lines = [TRY_AGAIN_TEXT, f"Gehört: {result.heard}",
                 f"Erwartet: {result.expected}"]

    if answer_status == "ok":
        lines.append("🗂️ Doğru sayıldı · zählt als gewusst")
    elif answer_status == "stale":
        lines.append("⌛ Çok geç · zu alt – zählt nicht mehr")
    return "\n".join(lines)
