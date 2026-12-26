"""Her trained styles (voice_ws.tara_voice): a real whisper at night, her own laugh where she writes one, only when the
voice server has them; otherwise the hushed night voice and the spliced laugh clips, as before."""
import asyncio
import io
import wave

import httpx
import numpy as np

import rocky_voice
import voice_ws

TARA, NIGHT = {"voice": "tara"}, {"voice": "tara", "whisper": True}


def _served(monkeypatch, *voices):
    monkeypatch.setitem(voice_ws._tts_caps, "engine", "orpheus")
    monkeypatch.setitem(voice_ws._tts_caps, "voices", ("cara", *voices))


def test_each_piece_gets_the_voice_that_fits(monkeypatch):
    _served(monkeypatch, "cara_whisper", "cara_laugh")
    assert voice_ws.tara_voice("Goodnight.", NIGHT) == "cara_whisper"
    assert voice_ws.tara_voice("You did not. <laugh> Wow.", TARA) == "cara_laugh"
    assert voice_ws.tara_voice("You did not. <laugh> Wow.", NIGHT) == "cara_whisper"  # at night the whisper wins
    assert voice_ws.tara_voice("Sure.", TARA) == "cara"
    assert voice_ws.tara_voice("Sure.", {"voice": "leo", "whisper": True}) == ""      # Rocky keeps his own


def test_without_them_on_the_server_she_sounds_as_before(monkeypatch):
    _served(monkeypatch)
    assert voice_ws.tara_voice("Goodnight.", NIGHT) == "cara"
    assert voice_ws.tara_voice("Ha. <laugh> No.", TARA) == "cara"
    monkeypatch.setattr(voice_ws, "TARA_WHISPER_VOICE", "")  # turned off: back to the hush
    _served(monkeypatch, "cara_whisper")
    assert voice_ws.tara_voice("Goodnight.", NIGHT) == "cara"


def test_a_real_whisper_isnt_hushed_again():
    x = (np.sin(np.arange(24000) / 24000 * 2 * np.pi * 200) * 0.3).astype(np.float32)
    hushed = rocky_voice.process(x, 24000, style=NIGHT)
    whispered = rocky_voice.process(x, 24000, style={**NIGHT, "whispered": True})
    assert len(hushed) > len(whispered) == len(x)                        # no night tempo on the real whisper
    assert np.allclose(whispered, x * rocky_voice.HUSH_LEVEL, atol=1e-6)  # only quieter, the same at night as ever


def _wav(seconds=0.5):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes((np.full(int(24000 * seconds), 3000)).astype("<i2").tobytes())
    return b.getvalue()


def _speak(monkeypatch, text, style):
    sent = []

    def handler(req):
        sent.append(__import__("json").loads(req.content))
        return httpx.Response(200, content=_wav())
    monkeypatch.setattr(voice_ws, "laugh_pcm", lambda kind, rate=24000: (_ for _ in ()).throw(AssertionError("spliced")))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await voice_ws._tts(http, text, style)
    return asyncio.run(go()), sent


def test_her_laugh_is_said_whole_by_the_laughing_voice(monkeypatch):
    _served(monkeypatch, "cara_laugh")
    wav, sent = _speak(monkeypatch, "Okay, no. <laugh> You did not.", TARA)
    assert wav and sent == [{"text": "Okay, no. You did not.", "voice": "cara_laugh"}]  # one request, no clip, no tag


def test_at_night_she_whispers_with_the_whisper_voice(monkeypatch):
    _served(monkeypatch, "cara_whisper")
    wav, sent = _speak(monkeypatch, "Goodnight, Daniel.", NIGHT)
    assert wav and sent == [{"text": "Goodnight, Daniel.", "voice": "cara_whisper"}]
