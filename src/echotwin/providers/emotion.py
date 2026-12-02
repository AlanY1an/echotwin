"""Audio-only emotion inference, separate from the main transcript.

Input is an immutable 48 kHz mono int16 snapshot. Neither backend owns a
shared audio buffer, so simultaneous speakers cannot mix their recordings.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import threading

import numpy as np
from loguru import logger

from echotwin.audio.resampler import Resampler

EMOTION2VEC_REPO = "emotion2vec/emotion2vec_plus_base"
EMOTION2VEC_REVISION = "b318240bfe67db81a8c572ecb37ce9c3759b81c9"
_LABELS = {x.lower(): x for x in
           ("ANGRY", "DISGUSTED", "FEARFUL", "HAPPY", "NEUTRAL", "SAD", "SURPRISED")}


@dataclass(frozen=True)
class EmotionResult:
    emotion: str
    confidence: float | None = None
    raw_emotion: str | None = None


def parse_emotion2vec(row: dict, min_confidence: float = .5) -> EmotionResult:
    labels, scores = row.get("labels", []), row.get("scores", [])
    if not labels or len(labels) != len(scores):
        raise ValueError("Emotion labels and scores must be nonempty and aligned")
    scores = [float(s) for s in scores]
    if any(not math.isfinite(s) or not 0 <= s <= 1 for s in scores):
        raise ValueError("Invalid emotion score")
    best = max(range(len(scores)), key=scores.__getitem__)
    raw = str(labels[best]).rsplit("/", 1)[-1].lower()
    emotion = _LABELS.get(raw, "NEUTRAL")
    if scores[best] < min_confidence:
        emotion = "NEUTRAL"
    return EmotionResult(emotion, scores[best], raw.upper())


class SenseVoiceEmotion:
    def __init__(self, *, model_dir="models/SenseVoiceSmall", device="cpu", language="auto"):
        self._settings = dict(model_dir=model_dir, device=device, language=language)

    async def analyze(self, pcm_48k: bytes) -> EmotionResult | None:
        from .asr.funasr_local import FunASRLocal
        # Per-request buffers; FunASRLocal shares/serializes the underlying model.
        asr = FunASRLocal(**self._settings)
        await asr.open()
        try:
            await asr.feed_audio(pcm_48k)
            result = await asr.end_utterance()
            return EmotionResult(result.emotion) if result else None
        finally:
            await asr.close()


class Emotion2vec:
    def __init__(self, *, device="cpu", min_confidence=.5):
        self._device = device
        self._min_confidence = min_confidence
        self._model = None
        self._load_lock = asyncio.Lock()
        # Keep native model calls serialized even if an awaiting task is cancelled.
        self._infer_lock = threading.Lock()

    async def preload(self):
        async with self._load_lock:
            if self._model is not None:
                return

            def load():
                from huggingface_hub import snapshot_download
                from huggingface_hub.errors import LocalEntryNotFoundError
                from funasr import AutoModel
                settings = dict(revision=EMOTION2VEC_REVISION,
                    allow_patterns=["config.yaml", "configuration.json", "model.pt", "tokens.txt"])
                try:
                    path = snapshot_download(EMOTION2VEC_REPO, local_files_only=True, **settings)
                except LocalEntryNotFoundError:
                    path = snapshot_download(EMOTION2VEC_REPO, **settings)
                return AutoModel(model=path, device=self._device, disable_update=True,
                                 disable_pbar=True, disable_log=True)

            self._model = await asyncio.to_thread(load)

    async def analyze(self, pcm_48k: bytes) -> EmotionResult | None:
        if len(pcm_48k) < 9600:  # <100 ms
            return None
        await self.preload()

        def infer():
            with self._infer_lock:
                resampler = Resampler(48000, 16000)
                pcm16 = resampler.feed(pcm_48k) + resampler.flush()
                audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768
                rows = self._model.generate(input=audio, granularity="utterance",
                                           extract_embedding=False, disable_pbar=True)
                if not rows:
                    raise ValueError("Emotion model returned no result")
                return parse_emotion2vec(rows[0], self._min_confidence)

        return await asyncio.to_thread(infer)


class FallbackEmotion:
    """Latch to SenseVoice after a primary error; retry primary on next startup."""
    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback
        self.failed = False

    async def analyze(self, pcm_48k: bytes) -> EmotionResult | None:
        if not self.failed:
            try:
                return await self.primary.analyze(pcm_48k)
            except Exception as exc:
                self.failed = True
                logger.warning(f"[emotion] primary failed ({type(exc).__name__}); using SenseVoice until restart")
        return await self.fallback.analyze(pcm_48k)


def make_emotion_provider(asr_config):
    f = asr_config.funasr_local
    fallback = SenseVoiceEmotion(model_dir=f.model_dir, device=f.device, language=f.language)
    if asr_config.emotion_provider == "sensevoice":
        return fallback
    e = asr_config.emotion2vec
    return FallbackEmotion(Emotion2vec(device=e.device, min_confidence=e.min_confidence), fallback)
