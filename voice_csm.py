"""Tara's voice on Sesame CSM-1B (2026-12-24), a drop-in for the voice server the core already calls.

He asked for THURSDAY to be Samantha "100% (minus the actress's voice)", and found her current voice bland. In a
blind A/B (artifact 8DuBN9L3hPbfLwHnsuU1JZ) CSM spoke her new lines cloned from 9 s of her own voice (cara, not any
actress), first audio ~330 ms against ~500 ms, 1.4x real time alone. CSM keeps the clone through a reference clip
and its transcript, given as the first segment of every request.

Same API as the voice server (thursday-voice): GET /health, POST /speak/file (a WAV), POST /speak/stream (raw 16-bit
mono PCM while it's made; closing the request stops it, which is how a barge-in cancels). Only Tara's voice is made
here; anything else (Rocky's leo) goes to the voice server unchanged (CSM_FALLBACK), so one TTS address serves both.

Runs natively for the GPU (MLX), bound to 127.0.0.1: scripts/run_csm_native.sh. Switching the core over is
THURSDAY_TTS_PORT=9002 in .env; back is 9001.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import threading
import time
import wave

import httpx
import numpy as np
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse

FALLBACK = os.getenv("CSM_FALLBACK", "http://127.0.0.1:9001").rstrip("/")
VOICE = os.getenv("CSM_VOICE", "cara")  # the core's TARA_TTS_VOICE
MODEL = os.getenv("CSM_MODEL", "mlx-community/csm-1b")
REF_WAV = os.path.expanduser(os.getenv("CSM_REF_WAV", "~/thursday-csm/ref/cara-ref.wav"))
REF_TEXT = os.getenv("CSM_REF_TEXT", "Okay, so here's the thing. I've been thinking about it all day, and honestly? "
                                     "I think you were right. It's a little annoying, but I'll admit it.")
STREAM_EVERY_S = float(os.getenv("CSM_STREAM_EVERY_S", "0.3"))  # audio decoded and sent this often while it's made

log = logging.getLogger("voice_csm")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app = FastAPI()
_model = None
_lock = threading.Lock()  # one voice at a time, as the voice server: the GPU is shared with her model


def _load():
    global _model
    if _model is None:
        from mlx_audio.tts.utils import load_model
        started = time.monotonic()
        _model = load_model(MODEL)
        list(_say("Hi."))  # the first generation compiles; do it now, not on his first reply
        log.info("CSM ready in %.1f s (voice %s, reference %s)", time.monotonic() - started, VOICE, REF_WAV)
    return _model


# What the core sends is written for the voice server: Orpheus's <laugh>/<chuckle>, gesture tags, Markdown leftovers.
# CSM would read them aloud, so they go (an *emphasized* word keeps its word); a laugh is left to how it's said.
_TAGS = re.compile(r"<[^>]{1,24}>")


def clean(text: str) -> str:
    text = _TAGS.sub(" ", text or "")
    text = re.sub(r"[#_`~|>*]+", " ", text)
    text = " ".join(text.split())
    return text if re.search(r"\w", text) else ""  # nothing left to say: 204, as the voice server does


def _say(text: str):
    """Her voice for one piece, as float chunks while it's made."""
    model = _model
    for result in model.generate(text=text, ref_audio=REF_WAV, ref_text=REF_TEXT, voice_match=False,
                                 stream=True, streaming_interval=STREAM_EVERY_S):
        yield np.asarray(result.audio, dtype=np.float32)


def _pcm(chunk: np.ndarray) -> bytes:
    return (np.clip(chunk, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def _wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_load().sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


@app.on_event("startup")
def _startup() -> None:
    _load()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "engine": "csm", "voice": VOICE, "streaming": True, "sample_rate": _load().sample_rate}


async def _passthrough(request: Request, path: str, body: bytes):
    """Not Tara (Rocky's leo, or no voice): the voice server makes it, as before."""
    if path.endswith("/stream"):
        client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5))
        upstream = await client.send(client.build_request("POST", FALLBACK + path, content=body,
                                                          headers={"Content-Type": "application/json"}), stream=True)

        async def relay():
            try:
                async for data in upstream.aiter_bytes():
                    yield data
            finally:
                await upstream.aclose()
                await client.aclose()
        return StreamingResponse(relay(), status_code=upstream.status_code,
                                 media_type=upstream.headers.get("content-type", "application/octet-stream"))
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5)) as client:
        r = await client.post(FALLBACK + path, content=body, headers={"Content-Type": "application/json"})
    return Response(r.content, status_code=r.status_code, media_type=r.headers.get("content-type"))


@app.post("/speak/file")
async def speak_file(request: Request):
    body = await request.body()
    req = await request.json()
    if req.get("voice") != VOICE:
        return await _passthrough(request, "/speak/file", body)
    text = clean(req.get("text", ""))
    if not text:
        return Response(status_code=204)
    started = time.monotonic()

    def render() -> bytes:
        with _lock:
            return b"".join(_pcm(c) for c in _say(text))
    pcm = await asyncio.to_thread(render)  # off the event loop: /health and Rocky's passthrough keep answering
    log.info("file: %d chars -> %.1f s in %.0f ms", len(text), len(pcm) / 2 / _load().sample_rate,
             (time.monotonic() - started) * 1000)
    return Response(_wav(pcm), media_type="audio/wav")


@app.post("/speak/stream")
async def speak_stream(request: Request):
    body = await request.body()
    req = await request.json()
    if req.get("voice") != VOICE:
        return await _passthrough(request, "/speak/stream", body)
    text = clean(req.get("text", ""))
    if not text:
        return Response(status_code=204)

    # Made in a worker thread that holds the voice until it's done; chunks come back through a queue. When he cuts
    # in, the core closes the request: the finally below sets `stop`, the worker ends after its current step and lets
    # the voice go. (Holding the lock inside the response's own generator kept it held after a hang-up: the next
    # piece waited forever, 2026-12-24.)
    loop, queue, stop = asyncio.get_running_loop(), asyncio.Queue(), threading.Event()

    def work() -> None:
        started, first, sent = time.monotonic(), None, 0
        try:
            with _lock:
                for chunk in _say(text):
                    if stop.is_set():
                        break
                    if first is None:
                        first = time.monotonic() - started
                    data = _pcm(chunk)
                    sent += len(data)
                    loop.call_soon_threadsafe(queue.put_nowait, data)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)
            log.info("stream: %d chars, first audio %.0f ms, %.1f s in %.0f ms%s", len(text), (first or 0) * 1000,
                     sent / 2 / _load().sample_rate, (time.monotonic() - started) * 1000,
                     " (cut off)" if stop.is_set() else "")

    threading.Thread(target=work, daemon=True, name="csm-stream").start()

    async def chunks():
        try:
            while (data := await queue.get()) is not None:
                yield data
        finally:
            stop.set()
    return StreamingResponse(chunks(), media_type="application/octet-stream")
