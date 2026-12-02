import asyncio
import threading
from types import SimpleNamespace

import pytest

from echotwin.config import ASRCfg
from echotwin.providers.asr.base import ASRResult
from echotwin.providers.asr.qwen3_mlx import Qwen3MLXASR
from echotwin.providers.factory import make_asr


PCM = b"\x01\x00" * 24000


@pytest.mark.parametrize("language", ["zh", "en"])
def test_factory_selects_qwen_without_forcing_persona_language(language):
    cfg = SimpleNamespace(asr=ASRCfg(provider="qwen3_mlx"))
    assert isinstance(make_asr(cfg, language), Qwen3MLXASR)


@pytest.mark.parametrize("tokens", [0, 2049])
def test_invalid_generation_budget_rejected(tokens):
    with pytest.raises(ValueError):
        ASRCfg(qwen3_mlx={"max_tokens": tokens})


async def test_speculation_keeps_audio_then_adoption_supplies_emotion(monkeypatch):
    asr = Qwen3MLXASR()
    seen = []
    def infer(pcm):
        seen.append(pcm)
        return ASRResult("hello，现在几点？")
    monkeypatch.setattr(asr, "_infer_sync", infer)
    await asr.feed_audio(PCM)
    result, marker = await asr.speculate()
    assert result.text == "hello，现在几点？"
    assert marker == asr.buffered_bytes() == len(PCM)
    assert asr.last_utterance_pcm == b""
    asr.drop_buffer()
    assert asr.buffered_bytes() == 0
    assert asr.last_utterance_pcm == PCM
    assert seen == [PCM]


async def test_resumed_speech_invalidates_speculation(monkeypatch):
    asr = Qwen3MLXASR()
    seen = []
    def infer(pcm):
        seen.append(pcm)
        return ASRResult("第一部分" if pcm == PCM else "完整的一句")
    monkeypatch.setattr(asr, "_infer_sync", infer)
    await asr.feed_audio(PCM)
    _, marker = await asr.speculate()
    await asr.feed_audio(PCM)
    assert marker != asr.buffered_bytes()
    assert (await asr.end_utterance()).text == "完整的一句"
    assert seen == [PCM, PCM * 2]
    assert asr.last_utterance_pcm == PCM * 2


async def test_final_inference_detaches_buffer_before_next_speech(monkeypatch):
    asr = Qwen3MLXASR()
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []
    async def infer(pcm):
        seen.append(pcm)
        entered.set()
        await release.wait()
        return ASRResult("done")
    monkeypatch.setattr(asr, "_infer", infer)
    await asr.feed_audio(PCM)
    task = asyncio.create_task(asr.end_utterance())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await asr.feed_audio(PCM * 2)
        release.set()
        await task
        assert seen == [PCM]
        assert asr.last_utterance_pcm == PCM
        assert asr.buffered_bytes() == len(PCM) * 2
    finally:
        release.set()
        await task


async def test_cancellation_cannot_overlap_native_inference_across_users(monkeypatch):
    alice, bob = Qwen3MLXASR(), Qwen3MLXASR()
    entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
    seen = []
    def infer(self, pcm):
        seen.append(pcm)
        if len(seen) == 1:
            entered.set()
            assert release.wait(3)
        else:
            second_entered.set()
        return ASRResult("done")
    monkeypatch.setattr(Qwen3MLXASR, "_infer_sync", infer)
    await alice.feed_audio(PCM)
    await bob.feed_audio(PCM * 2)
    first = asyncio.create_task(alice.speculate())
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(bob.end_utterance())
        await asyncio.sleep(.05)
        assert not second_entered.is_set()
        release.set()
        assert (await asyncio.wait_for(second, 2)).text == "done"
        assert seen == [PCM, PCM * 2]
        assert alice.buffered_bytes() == len(PCM)
        assert bob.last_utterance_pcm == PCM * 2
    finally:
        release.set()
        await asyncio.gather(first, *([second] if second else []), return_exceptions=True)


async def test_too_short_audio_does_not_run_model(monkeypatch):
    asr = Qwen3MLXASR()
    def infer(pcm):
        pytest.fail("Do not infer on a tiny noise blip")
    monkeypatch.setattr(asr, "_infer_sync", infer)
    await asr.feed_audio(b"\0" * 100)
    assert await asr.speculate() == (None, -1)
    assert await asr.end_utterance() is None
    assert asr.buffered_bytes() == 0
    await asr.close()
    assert asr.last_utterance_pcm == b""


async def test_failed_inference_does_not_retain_previous_text(monkeypatch):
    asr = Qwen3MLXASR()
    def infer(pcm):
        raise RuntimeError("Metal failure")
    monkeypatch.setattr(asr, "_infer_sync", infer)
    await asr.feed_audio(PCM)
    assert await asr.speculate() == (None, len(PCM))
    assert await asr.end_utterance() is None
    assert asr.buffered_bytes() == 0


@pytest.mark.parametrize("resume", [False, True])
async def test_bot_finalization_adopts_or_reruns_and_preserves_emotion_audio(monkeypatch, resume):
    from echotwin.bot import VoiceAgentBot
    from echotwin.session import SessionState

    asr = Qwen3MLXASR()
    calls, emotions = [], []
    def infer(pcm):
        calls.append(pcm)
        return ASRResult("现在几点了" if pcm == PCM else "现在几点了 and what is the weather")
    monkeypatch.setattr(asr, "_infer_sync", infer)
    await asr.feed_audio(PCM)
    spec = asyncio.create_task(asr.speculate())
    await spec
    if resume:
        await asr.feed_audio(PCM)
    session = SimpleNamespace(asrs={1: asr}, opus_ok={1: 50}, is_audible=False,
                              state=SessionState.IDLE, utterance_queue=asyncio.Queue())
    # Existing queued work skips network TTS pre-opening in this integration test.
    await session.utterance_queue.put("existing")
    setattr(session, "_spec_task_1", spec)
    bot = SimpleNamespace(
        config=SimpleNamespace(asr=ASRCfg(provider="qwen3_mlx"), bot=SimpleNamespace(organic=None)),
        get_guild=lambda _: None, addressee_detector=None, wake_matcher=None,
        _spawn_emotion_sidecar=lambda s, uid, pcm: emotions.append((uid, pcm)),
        _dequeue_user=lambda s, uid: None,
    )
    await VoiceAgentBot._finalize_utterance(bot, session, 1, 1, "speaker", source="test", ok_at_start=0)
    assert await session.utterance_queue.get() == "existing"
    utterance = await session.utterance_queue.get()
    assert utterance.text == ("现在几点了 and what is the weather" if resume else "现在几点了")
    assert len(calls) == (2 if resume else 1)
    assert emotions == [(1, PCM * (2 if resume else 1))]
    assert asr.buffered_bytes() == 0
