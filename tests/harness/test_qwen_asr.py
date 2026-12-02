"""Offline Qwen smoke tests: real pinned weights; skip if not installed/cached."""
import importlib.util
from pathlib import Path
import platform
import re

import pytest

from echotwin.providers.asr.qwen3_mlx import QWEN_REVISION, Qwen3MLXASR
from tests.harness._utils import load_pcm48k_mono

_CACHE = Path.home() / ".cache/huggingface/hub/models--mlx-community--Qwen3-ASR-0.6B-8bit/snapshots" / QWEN_REVISION
pytestmark = pytest.mark.skipif(
    platform.system() != "Darwin" or platform.machine() != "arm64"
    or importlib.util.find_spec("mlx_audio") is None
    or not (_CACHE / "model.safetensors").exists(),
    reason="requires Apple Silicon, qwen-mlx extra and cached Qwen weights",
)


@pytest.mark.parametrize("fixture,expected", [
    ("short", "你好"), ("medium", "现在几点了"),
    ("long", "今天天气怎么样我想出门跑步顺便买点东西"),
    ("wake_only", "一点点点"), ("wake_query", "一点点点现在几点"),
    ("code_switch", "hello现在几点了"),
    ("quiet", "现在几点了"), ("noisy", "现在几点了"),
])
async def test_real_qwen_transcription_and_speculation(fixture, expected):
    asr = Qwen3MLXASR()
    await asr.open()
    pcm = load_pcm48k_mono(fixture).tobytes()
    try:
        # Same 20ms, 48k mono PCM frames delivered by Discord's decoder.
        for offset in range(0, len(pcm), 1920):
            await asr.feed_audio(pcm[offset:offset + 1920])
        result, marker = await asr.speculate()
        assert result is not None
        assert re.sub(r"[\W_]+", "", result.text).lower() == expected
        assert marker == asr.buffered_bytes() == len(pcm)
        asr.drop_buffer()
        assert asr.last_utterance_pcm == pcm
        assert await asr.end_utterance() is None
    finally:
        await asr.close()


async def test_real_qwen_silence_is_empty():
    asr = Qwen3MLXASR()
    await asr.open()
    try:
        await asr.feed_audio(b"\0" * (48000 * 2 * 3))
        assert await asr.end_utterance() is None
    finally:
        await asr.close()
