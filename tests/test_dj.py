"""DJ mode's decks (dj.py): Daniel's alone, songs fetched in ranges (one plain GET is held to playback speed), held in memory."""
import asyncio
import shutil

import httpx
import numpy as np
import pytest

import dj

OWNER = {"id": "owner"}


def test_only_daniel_and_only_when_switched_on(monkeypatch):
    monkeypatch.setattr(dj, "DJ_MODE", False)
    assert not dj.allowed(OWNER)
    monkeypatch.setattr(dj, "DJ_MODE", True)
    assert dj.allowed(OWNER) and not dj.allowed({"id": "guest"}) and not dj.allowed(None)


def _youtube(monkeypatch, size, range_bytes=10, known=False):
    """A fake song of `size` bytes that only answers byte ranges; returns the Range headers asked for."""
    body, asked = bytes(range(256)) * (size // 256 + 1), []
    body = body[:size]
    monkeypatch.setattr(dj, "RANGE_BYTES", range_bytes)
    monkeypatch.setattr(dj, "_resolve", lambda vid: {"url": "https://media.example/a", "title": "Song", "artist": "Band",
                                                      "duration": 200, "acodec": "opus", "http_headers": {"User-Agent": "x"},
                                                      **({"filesize": size} if known else {})})
    monkeypatch.setattr(dj, "_held", type(dj._held)())

    def answer(req):
        rng = req.headers["range"]
        asked.append(rng)
        start, end = (int(x) for x in rng.split("=")[1].split("-"))
        if start >= size:
            return httpx.Response(416)
        if known and end >= size:
            return httpx.Response(403)  # YouTube: a range past the end of a file it gave the size of
        return httpx.Response(206, content=body[start:end + 1])
    real = httpx.AsyncClient
    monkeypatch.setattr(dj.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    return body, asked


@pytest.mark.parametrize("size, ranges", [(25, 3), (30, 4), (5, 1)])  # 30: whole ranges, then one past the end
def test_a_song_comes_in_ranges_whole(monkeypatch, size, ranges):
    body, asked = _youtube(monkeypatch, size)
    track = asyncio.run(dj.fetch("abcdefghijk"))
    assert track.data == body and len(asked) == ranges and asked[0] == "bytes=0-9"
    assert (track.title, track.artist, track.duration_s) == ("Song", "Band", 200.0)


@pytest.mark.parametrize("size, ranges", [(25, 3), (30, 3), (5, 1)])
def test_with_its_size_known_no_range_runs_past_the_end(monkeypatch, size, ranges):
    body, asked = _youtube(monkeypatch, size, known=True)
    assert asyncio.run(dj.fetch("abcdefghijk")).data == body and len(asked) == ranges


def test_songs_are_held_and_shared(monkeypatch):
    _, asked = _youtube(monkeypatch, 5)
    monkeypatch.setattr(dj, "KEEP", 2)

    async def go():
        a, b = await asyncio.gather(dj.fetch("aaaaaaaaaaa"), dj.fetch("aaaaaaaaaaa"))  # two asks, one download
        await dj.fetch("bbbbbbbbbbb")
        await dj.fetch("aaaaaaaaaaa")  # held: no download
        await dj.fetch("ccccccccccc")  # pushes out b, the oldest
        return a is b
    assert asyncio.run(go()) and len(asked) == 3 and list(dj._held) == ["aaaaaaaaaaa", "ccccccccccc"]


def test_something_too_big_isnt_a_song(monkeypatch):
    _youtube(monkeypatch, 50)
    monkeypatch.setattr(dj, "MAX_BYTES", 25)
    with pytest.raises(ValueError, match="not a song"):
        asyncio.run(dj.fetch("abcdefghijk"))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is in the core image, not the test runner")
def test_decks_decode_from_any_point():
    wav = _tone_wav(3.0)
    track = dj.Track("x", "Tone", "", 3.0, "pcm", wav)
    whole = asyncio.run(track.decode())
    late = asyncio.run(track.decode(2.0))
    assert whole.shape[1] == dj.CHANNELS and abs(len(whole) / dj.RATE - 3.0) < 0.05 and abs(len(late) / dj.RATE - 1.0) < 0.05


def _tone_wav(seconds):
    import io
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes((np.sin(np.arange(int(44100 * seconds)) / 44100 * 2 * np.pi * 440) * 9000).astype("<i2").tobytes())
    return b.getvalue()


def test_a_refused_address_is_asked_for_again(monkeypatch):
    body, asked = _youtube(monkeypatch, 5, known=True)
    refusals = iter([True, True, False])
    real = httpx._client.AsyncClient  # the real one: _youtube patched httpx.AsyncClient
    monkeypatch.setattr(dj.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(
        lambda req: httpx.Response(403) if next(refusals) else httpx.Response(206, content=body))))
    assert asyncio.run(dj.fetch("abcdefghijk")).data == body  # the third address worked
    refusals = iter([True] * dj.TRIES)
    monkeypatch.setattr(dj, "_held", type(dj._held)())
    with pytest.raises(RuntimeError, match="refused abcdefghijk") as err:
        asyncio.run(dj.fetch("abcdefghijk"))
    assert "media.example" not in str(err.value)  # never the address: it names his home IP
