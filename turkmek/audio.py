"""Erzeugt Sprachnachrichten zu Wörtern und Grammatik-Bits.

    python -m turkmek.audio              # alles, was fehlt oder veraltet ist
    python -m turkmek.audio --only kapi  # nur ein Wort (Karte + Was-Clip)
    python -m turkmek.audio --bits       # nur die Grammatik-Bits
    python -m turkmek.audio --was        # nur die Hör-Nudge-Clips (nur das Wort)
    python -m turkmek.audio --all        # alles neu

Gesprochen wird lokal mit Piper (tr_TR-dfki-medium), umgewandelt mit ffmpeg
in OGG/Opus – das Format, das Telegram als Voice Note abspielt. Die fertigen
Dateien liegen in assets/audio und werden wie Karten eingecheckt: Der Bot
selbst braucht weder Piper noch ffmpeg.

Modell einmalig holen:
    python -m piper.download_voices tr_TR-dfki-medium --data-dir data/models/piper
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import AUDIO_DIR, DATA_DIR
from .content import load_words
from .grammar import load_bits

WORDS_DIR = AUDIO_DIR / "words"
BITS_DIR = AUDIO_DIR / "bits"
WAS_DIR = AUDIO_DIR / "was"
MANIFEST = AUDIO_DIR / ".manifest.json"

PIPER_DIR = DATA_DIR / "models" / "piper"
PIPER_MODEL = "tr_TR-dfki-medium"
SENTENCE_SILENCE = 0.45
# Bei Änderungen an Stimme/Format hochzählen, damit das Manifest alte Clips
# als veraltet erkennt.
STYLE_VERSION = 1


class AudioToolError(RuntimeError):
    pass


def piper_model_path():
    return PIPER_DIR / f"{PIPER_MODEL}.onnx"


def _digest(text):
    payload = f"{text}|{PIPER_MODEL}|v{STYLE_VERSION}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def word_text(word):
    """Wort, kurze Pause, Beispielsatz – in einem Clip."""
    return f"{word['tr']}. {word['example']['tr']}"


def bit_text(bit):
    return bit["example"]["tr"]


def was_text(word):
    """Nur das Wort – für die Hör-Nudge „Was war das?“."""
    return f"{word['tr']}."


def _run(cmd, **kwargs):
    try:
        return subprocess.run(cmd, check=True, capture_output=True, **kwargs)
    except FileNotFoundError as exc:
        raise AudioToolError(f"Werkzeug fehlt: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", "replace").strip()
        raise AudioToolError(f"{cmd[0]} schlug fehl: {detail}") from exc


def synthesize(text, dest):
    """Text -> OGG/Opus an `dest` (Piper → WAV → ffmpeg)."""
    model = piper_model_path()
    if not model.exists():
        raise AudioToolError(
            f"Piper-Stimme fehlt: {model}\n"
            "Einmalig holen:\n"
            f"  python -m piper.download_voices {PIPER_MODEL} "
            f"--data-dir {PIPER_DIR}"
        )
    if shutil.which("ffmpeg") is None:
        raise AudioToolError("ffmpeg fehlt – wird zum Umwandeln in OGG/Opus gebraucht.")

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "clip.wav"
        _run(
            [
                sys.executable, "-m", "piper",
                "-m", str(model),
                "-f", str(wav),
                "--sentence-silence", str(SENTENCE_SILENCE),
            ],
            input=text.encode("utf-8"),
        )
        _run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(wav),
                "-c:a", "libopus", "-b:a", "24k",
                "-application", "voip",
                "-ac", "1", "-ar", "48000",
                str(dest),
            ]
        )
    return dest


def _render(kind, item_id, text, out_dir, force=False, quiet=False):
    path = out_dir / f"{item_id}.ogg"
    digest = _digest(text)
    key = f"{kind}/{item_id}"

    manifest = _load_manifest()
    if not force and manifest.get(key) == digest and path.exists():
        if not quiet:
            print(f"  {item_id:<14} unverändert")
        return False

    synthesize(text, path)
    manifest[key] = digest
    _save_manifest(manifest)

    if not quiet:
        print(f"  {item_id:<14} gesprochen")
    return True


def render_word_audio(word, force=False, quiet=False):
    return _render("words", word["id"], word_text(word), WORDS_DIR,
                   force=force, quiet=quiet)


def render_bit_audio(bit, force=False, quiet=False):
    return _render("bits", bit["id"], bit_text(bit), BITS_DIR,
                   force=force, quiet=quiet)


def render_was_audio(word, force=False, quiet=False):
    return _render("was", word["id"], was_text(word), WAS_DIR,
                   force=force, quiet=quiet)


def _load_manifest():
    if MANIFEST.exists():
        try:
            return json.loads(MANIFEST.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _save_manifest(data):
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(data, indent=2, sort_keys=True),
                        encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Sprachnachrichten zu Wörtern, Bits und Hör-Nudges erzeugen"
    )
    parser.add_argument("--all", action="store_true", help="alles neu sprechen")
    parser.add_argument("--only", nargs="+", metavar="ID", help="nur diese Wörter")
    parser.add_argument("--bits", action="store_true",
                        help="nur die Grammatik-Bits sprechen")
    parser.add_argument("--was", action="store_true",
                        help="nur die Hör-Nudge-Clips (nur das Wort) sprechen")
    parser.add_argument("--force", action="store_true",
                        help="auch unveränderte neu sprechen")
    args = parser.parse_args(argv)

    words = load_words()
    bits = load_bits()
    force = args.force or args.all

    if args.bits:
        print(f"Spreche {len(bits)} Bits")
        changed = sum(render_bit_audio(bit, force=force) for bit in bits)
        print(f"{changed} geändert, {len(bits) - changed} unverändert")
        return

    if args.was:
        print(f"Spreche {len(words)} Was-Clips")
        changed = sum(render_was_audio(word, force=force) for word in words)
        print(f"{changed} geändert, {len(words) - changed} unverändert")
        return

    if args.only:
        wanted = set(args.only)
        unknown = wanted - {w["id"] for w in words}
        if unknown:
            raise SystemExit(f"Unbekannte IDs: {', '.join(sorted(unknown))}")
        words = [w for w in words if w["id"] in wanted]
        changed = sum(render_word_audio(w, force=force) for w in words)
        was_changed = sum(render_was_audio(w, force=force) for w in words)
        print(f"{changed + was_changed} geändert "
              f"({changed} Wörter, {was_changed} Was-Clips), "
              f"{2 * len(words) - changed - was_changed} unverändert")
        return

    try:
        changed = sum(render_word_audio(w, force=force, quiet=True)
                      for w in words)
        print(f"{len(words)} Wörter geprüft, {changed} geändert")
        bit_changed = sum(render_bit_audio(bit, force=force, quiet=True)
                          for bit in bits)
        print(f"{len(bits)} Bits geprüft, {bit_changed} geändert")
        was_changed = sum(render_was_audio(w, force=force, quiet=True)
                          for w in words)
        print(f"{len(words)} Was-Clips geprüft, {was_changed} geändert")
    except AudioToolError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
