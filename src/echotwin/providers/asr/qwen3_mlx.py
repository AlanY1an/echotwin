"""Qwen3-ASR 0.6B, MLX 8-bit: bilingual batch ASR on Apple Silicon.

Model loading and inference share one native worker across speakers. Cancelling
an asyncio waiter cannot stop a running Metal call, so an asyncio lock alone
would permit overlapping calls after cancellation. The worker keeps them serial.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import platform

import numpy as np
from loguru import logger

from echotwin.audio.resampler import Resampler
from .base import ASRMode, ASRProvider, ASRResult


QWEN_REPO = "mlx-community/Qwen3-ASR-0.6B-8bit"
QWEN_REVISION = "89e96d92ba34aca20b3e29fb10cc284097d1219f"
QWEN_FILES = ["*.json", "*.txt", "*.safetensors"]
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qwen-asr")


def download_model() -> str:
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    kwargs = dict(repo_id=QWEN_REPO, revision=QWEN_REVISION, allow_patterns=QWEN_FILES)
    try:
        return snapshot_download(**kwargs, local_files_only=True)
    except LocalEntryNotFoundError:
        return snapshot_download(**kwargs)


class Qwen3MLXASR(ASRProvider):
    mode = ASRMode.BATCH
    # Accessed only on _WORKER, including initial warm-up and cache publication.
    _model = None

    def __init__(self, max_tokens: int = 256):
        self._max_tokens = max_tokens
        self._pcm_buffer = bytearray()
        self.last_utterance_pcm = b""

    @classmethod
    def _load_model(cls):
        if cls._model is not None:
            return cls._model
        if platform.system() != "Darwin" or platform.machine() != "arm64":
            raise RuntimeError("qwen3_mlx requires an Apple Silicon Mac; use sherpa_stream on other hosts")
        try:
            import mlx.core as mx
            from mlx_audio.stt import load
        except ImportError as exc:
            raise RuntimeError('Install Qwen dependencies with pip install -e ".[qwen-mlx]"') from exc

        logger.info("Loading Qwen3-ASR 0.6B (MLX 8-bit, shared)…")
        model = load(download_model())
        mx.eval(model.parameters())
        # Pay initial Metal compilation during startup, not the first voice turn.
        model.generate(mx.zeros(16000), max_tokens=16, temperature=0, verbose=False)
        mx.synchronize()
        cls._model = model
        logger.info("Qwen3-ASR 0.6B ready (automatic Chinese/English detection)")
        return model

    async def preload(self) -> None:
        await asyncio.get_running_loop().run_in_executor(_WORKER, self._load_model)

    async def open(self) -> None:
        await self.preload()
        self._pcm_buffer.clear()
        self.last_utterance_pcm = b""

    async def feed_audio(self, pcm_48k_mono: bytes) -> None:
        self._pcm_buffer.extend(pcm_48k_mono)

    def _infer_sync(self, snapshot: bytes) -> ASRResult | None:
        import mlx.core as mx

        model = self._load_model()
        resampler = Resampler(48000, 16000)
        pcm_16k = resampler.feed(snapshot) + resampler.flush()
        audio = np.frombuffer(pcm_16k, dtype=np.int16).astype(np.float32) / 32768.0
        # Leave language unset: a persona's reply language must not force STT.
        result = model.generate(mx.array(audio), max_tokens=self._max_tokens,
                                temperature=0, verbose=False)
        mx.synchronize()
        text = (result.text or "").strip()
        if not text:
            return None
        languages = getattr(result, "language", None) or []
        if isinstance(languages, str):
            languages = [languages]
        language = next((str(value).lower() for value in languages if value), "auto")
        language = {"chinese": "zh", "english": "en"}.get(language, language)
        return ASRResult(text=text, language=language)

    async def _infer(self, snapshot: bytes) -> ASRResult | None:
        if len(snapshot) < 9600:  # <100ms at 48kHz, mono int16
            return None
        try:
            return await asyncio.get_running_loop().run_in_executor(_WORKER, self._infer_sync, snapshot)
        except Exception:
            logger.exception("Qwen3-ASR inference failed")
            return None

    def buffered_bytes(self) -> int:
        return len(self._pcm_buffer)

    async def speculate(self) -> tuple[ASRResult | None, int]:
        snapshot = bytes(self._pcm_buffer)
        if len(snapshot) < 9600:
            return None, -1
        return await self._infer(snapshot), len(snapshot)

    def drop_buffer(self) -> None:
        # Speculation adoption must still supply audio to the emotion sidecar.
        self.last_utterance_pcm = bytes(self._pcm_buffer)
        self._pcm_buffer.clear()

    async def end_utterance(self) -> ASRResult | None:
        # Detach before the first await: incoming speech belongs to the next turn.
        snapshot = bytes(self._pcm_buffer)
        self.drop_buffer()
        return await self._infer(snapshot)

    async def close(self) -> None:
        self._pcm_buffer.clear()
        self.last_utterance_pcm = b""
        # The shared model/worker remain available to other users and guilds.
