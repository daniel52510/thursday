"""'Hey THURSDAY' on the Mac, for a phone on a stand (voice_ws stand mode): the satellite's wake word, without the
openwakeword package. Its pipeline, streamed the same way (openwakeword.utils.AudioFeatures): 16 kHz int16 in 80 ms
chunks -> melspectrogram (x/10 + 2) -> Google's speech embedding over 76-frame windows every 8 frames -> the wake
model over the last 16 embeddings. The three ONNX files live in brain/wake/ (private, like the voice): copied from
openWakeWord's resources and satellite/models/hey_thursday.onnx. A few ms of CPU per 80 ms."""
from __future__ import annotations

import os
from collections import deque

import numpy as np

WAKE_DIR = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "wake")
CHUNK = 1280  # 80 ms at 16 kHz
_sessions: dict = {}


def _session(name: str):
    if name not in _sessions:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        _sessions[name] = ort.InferenceSession(os.path.join(WAKE_DIR, f"{name}.onnx"), opts,
                                               providers=["CPUExecutionProvider"])
    return _sessions[name]


def available(model: str = "hey_thursday") -> bool:
    return all(os.path.exists(os.path.join(WAKE_DIR, f"{n}.onnx")) for n in ("melspectrogram", "embedding_model", model))


class WakeWord:
    """Feed 16 kHz int16 audio; get the wake score of each 80 ms step (0..1)."""

    def __init__(self, model: str = "hey_thursday", level_to: float | None = None, max_gain: float = 4.0) -> None:
        """level_to: bring the loudest 80 ms of the last ~3 s up to this dBFS (at most max_gain) before scoring. The
        phone's mic comes in without gain (the page turns AGC off) and quieter than the satellite's; at an eighth of
        the volume v1 found 8 of his 26 real "Hey THURSDAY"s, levelled 13, with no false wakes from talk or TV."""
        self.mel, self.emb, self.model = _session("melspectrogram"), _session("embedding_model"), _session(model)
        self.n = self.model.get_inputs()[0].shape[1]  # embeddings the model reads (16)
        self.level_to, self.max_gain = level_to, max_gain
        self.reset()

    def reset(self) -> None:
        self.raw: deque = deque(maxlen=16000 * 10)
        self.spec = np.ones((76, 32), np.float32)
        self.pending = np.zeros(0, np.int16)
        self.loud: deque = deque(maxlen=38)  # the last ~3 s of 80 ms RMS, for level_to
        self.gain = 1.0
        noise = np.random.randint(-1000, 1000, 16000 * 4).astype(np.int16)  # as openwakeword starts its buffer
        self.feats = self._clip_embeddings(noise)

    def _melspec(self, x: np.ndarray) -> np.ndarray:
        out = self.mel.run(None, {"input": x[None, :].astype(np.float32)})[0]
        return np.squeeze(out) / 10 + 2

    def _embed(self, windows: np.ndarray) -> np.ndarray:
        return self.emb.run(None, {"input_1": windows[..., None].astype(np.float32)})[0].reshape(len(windows), 96)

    def _clip_embeddings(self, x: np.ndarray) -> np.ndarray:
        spec = self._melspec(x)
        wins = np.stack([spec[i:i + 76] for i in range(0, spec.shape[0] - 75, 8)])
        return self._embed(wins)

    def feed(self, pcm: bytes | np.ndarray) -> list[float]:
        x = np.frombuffer(pcm, dtype="<i2") if isinstance(pcm, (bytes, bytearray)) else pcm.astype(np.int16)
        x = np.concatenate([self.pending, x])
        scores = []
        while len(x) >= CHUNK:
            chunk, x = x[:CHUNK], x[CHUNK:]
            if self.level_to is not None:
                f = chunk.astype(np.float32)
                self.loud.append(float(np.sqrt(np.mean(f * f))) + 1e-9)
                self.gain = min(self.max_gain, max(1.0, 10 ** (self.level_to / 20) * 32768 / max(self.loud)))
                chunk = np.clip(f * self.gain, -32768, 32767).astype(np.int16)
            self.raw.extend(chunk.tolist())
            tail = np.fromiter(self.raw, np.int16)[-(CHUNK + 160 * 3):]  # the chunk plus 30 ms of context
            self.spec = np.vstack([self.spec, self._melspec(tail)])[-970:]
            self.feats = np.vstack([self.feats, self._embed(self.spec[-76:][None])])[-120:]
            out = self.model.run(None, {self.model.get_inputs()[0].name: self.feats[-self.n:][None].astype(np.float32)})
            scores.append(float(np.asarray(out[0]).reshape(-1)[0]))
        self.pending = x
        return scores
