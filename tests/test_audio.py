"""Audio-Generator: Texte, Manifest, Piper/ffmpeg nur gemockt."""

import pytest

from turkmek import audio
from turkmek.content import load_words
from turkmek.grammar import load_bits

WORDS = {word["id"]: word for word in load_words()}
BITS = {bit["id"]: bit for bit in load_bits()}


def test_word_text_has_word_and_sentence():
    word = WORDS["kapi"]
    assert audio.word_text(word) == "kapı. Kapıyı kapatır mısın?"


def test_bit_text_is_example_sentence():
    bit = BITS["akkusativ"]
    assert audio.bit_text(bit) == bit["example"]["tr"]


def test_was_text_is_word_only():
    assert audio.was_text(WORDS["kapi"]) == "kapı."


def test_render_was_audio_uses_word_only(tmp_path, monkeypatch):
    calls = []

    def fake_synthesize(text, dest):
        calls.append(text)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"OggS")
        return dest

    monkeypatch.setattr(audio, "WAS_DIR", tmp_path / "was")
    monkeypatch.setattr(audio, "MANIFEST", tmp_path / ".manifest.json")
    monkeypatch.setattr(audio, "synthesize", fake_synthesize)

    word = WORDS["kapi"]
    assert audio.render_was_audio(word, quiet=True) is True
    assert calls == ["kapı."]
    assert (tmp_path / "was" / "kapi.ogg").exists()
    assert audio.render_was_audio(word, quiet=True) is False
    assert len(calls) == 1


def test_digest_depends_on_text():
    assert audio._digest("kapı") == audio._digest("kapı")
    assert audio._digest("kapı") != audio._digest("kapı.")


def test_render_skips_unchanged_and_respects_force(tmp_path, monkeypatch):
    calls = []

    def fake_synthesize(text, dest):
        calls.append((text, dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"OggS")
        return dest

    monkeypatch.setattr(audio, "WORDS_DIR", tmp_path / "words")
    monkeypatch.setattr(audio, "MANIFEST", tmp_path / ".manifest.json")
    monkeypatch.setattr(audio, "synthesize", fake_synthesize)

    word = WORDS["kapi"]
    assert audio.render_word_audio(word, quiet=True) is True
    assert len(calls) == 1
    path = tmp_path / "words" / "kapi.ogg"
    assert path.exists()

    # Unverändert: kein zweiter Lauf.
    assert audio.render_word_audio(word, quiet=True) is False
    assert len(calls) == 1

    # force spricht neu.
    assert audio.render_word_audio(word, force=True, quiet=True) is True
    assert len(calls) == 2

    # Text geändert: Manifest-Hash passt nicht mehr.
    changed = dict(word, tr="kapılar")
    assert audio.render_word_audio(changed, quiet=True) is True
    assert len(calls) == 3
    assert calls[-1][0].startswith("kapılar.")


def test_render_again_after_file_deleted(tmp_path, monkeypatch):
    def fake_synthesize(text, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"OggS")
        return dest

    monkeypatch.setattr(audio, "BITS_DIR", tmp_path / "bits")
    monkeypatch.setattr(audio, "MANIFEST", tmp_path / ".manifest.json")
    monkeypatch.setattr(audio, "synthesize", fake_synthesize)

    bit = BITS["akkusativ"]
    assert audio.render_bit_audio(bit, quiet=True) is True
    path = tmp_path / "bits" / f"{bit['id']}.ogg"
    path.unlink()
    assert audio.render_bit_audio(bit, quiet=True) is True


def test_unknown_only_id_exits():
    with pytest.raises(SystemExit):
        audio.main(["--only", "gibtsnicht"])


def test_synthesize_reports_missing_model(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "piper_model_path",
                        lambda: tmp_path / "fehlt.onnx")
    with pytest.raises(audio.AudioToolError):
        audio.synthesize("kapı", tmp_path / "out.ogg")


def test_synthesize_calls_piper_and_ffmpeg(tmp_path, monkeypatch):
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"")
    monkeypatch.setattr(audio, "piper_model_path", lambda: model)
    monkeypatch.setattr(audio.shutil, "which", lambda name: f"/bin/{name}")

    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs.get("input")))
        if "piper" in cmd:
            out = cmd[cmd.index("-f") + 1]
            with open(out, "wb") as handle:
                handle.write(b"RIFF")

    monkeypatch.setattr(audio, "_run", fake_run)

    dest = tmp_path / "out" / "kapi.ogg"
    audio.synthesize("kapı.", dest)

    assert len(seen) == 2
    piper_cmd, piper_input = seen[0]
    assert "-m" in piper_cmd and str(model) in piper_cmd
    assert piper_input == "kapı.".encode("utf-8")
    ffmpeg_cmd, _ = seen[1]
    assert ffmpeg_cmd[0] == "ffmpeg"
    assert "libopus" in ffmpeg_cmd
    assert ffmpeg_cmd[-1] == str(dest)
