"""Der Client muss die camelCase-Methodennamen der Bot-API treffen.

Telegram beantwortet falsch geschriebene Methoden wie `send_message` mit
404 Not Found. Die übrigen Tests nutzen FakeTelegram und würden das nie
bemerken, deshalb prüft dieser Test die tatsächlich aufgerufenen Pfade.
"""

import asyncio

import httpx

from turkmek.telegram import Telegram


def called_methods(action):
    async def run():
        seen = []

        def handler(request):
            seen.append(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 1}}
            )

        telegram = Telegram("123456:test-token")
        await telegram._client.aclose()
        telegram._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
        try:
            await action(telegram)
        finally:
            await telegram.close()
        return seen

    return asyncio.run(run())


def test_send_message_uses_camel_case():
    assert called_methods(
        lambda tg: tg.send_message(1, "hallo")
    ) == ["sendMessage"]


def test_send_photo_uses_camel_case(tmp_path):
    card = tmp_path / "kapi.jpg"
    card.write_bytes(b"\xff\xd8\xff")

    assert called_methods(
        lambda tg: tg.send_photo(1, card, "Kapi")
    ) == ["sendPhoto"]


def test_send_voice_uses_camel_case(tmp_path):
    clip = tmp_path / "kapi.ogg"
    clip.write_bytes(b"OggS")

    assert called_methods(
        lambda tg: tg.send_voice(1, clip, reply_to=7,
                                 disable_notification=True)
    ) == ["sendVoice"]


def test_edit_caption_uses_camel_case():
    assert called_methods(
        lambda tg: tg.edit_caption(1, 2, "caption")
    ) == ["editMessageCaption"]


def test_get_updates_uses_camel_case():
    assert called_methods(
        lambda tg: tg.get_updates(0)
    ) == ["getUpdates"]


def test_answer_callback_uses_camel_case():
    assert called_methods(
        lambda tg: tg.answer_callback("cb")
    ) == ["answerCallbackQuery"]


def test_get_file_and_download_file():
    import pytest
    from turkmek.telegram import TelegramError

    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/getFile"):
            return httpx.Response(
                200,
                json={"ok": True, "result": {"file_path": "voice/file.ogg"}},
            )
        return httpx.Response(200, content=b"OggS-data")

    async def run():
        telegram = Telegram("123456:test-token")
        await telegram._client.aclose()
        telegram._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
        try:
            path = await telegram.get_file("file-1")
            data = await telegram.download_file(path)
            return path, data
        finally:
            await telegram.close()

    path, data = asyncio.run(run())
    assert path == "voice/file.ogg"
    assert data == b"OggS-data"
    assert seen[0][0] == "POST"
    assert seen[0][1].endswith("/getFile")
    assert seen[1][0] == "GET"
    assert seen[1][1].endswith("/file/bot123456:test-token/voice/file.ogg")

    async def run_too_big():
        telegram = Telegram("123456:test-token")
        await telegram._client.aclose()
        telegram._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(TelegramError):
                await telegram.download_file("voice/file.ogg", max_bytes=2)
        finally:
            await telegram.close()

    asyncio.run(run_too_big())
