import asyncio
from types import SimpleNamespace

import pytest

from echotwin.providers.emotion import (
    EmotionResult, FallbackEmotion, SenseVoiceEmotion, parse_emotion2vec,
)


def test_label_mapping_uses_names_not_class_positions():
    result = parse_emotion2vec({"labels": ["开心/happy", "难过/sad", "中立/neutral"],
                               "scores": [.1, .8, .1]})
    assert result == EmotionResult("SAD", .8, "SAD")


def test_ambiguous_and_unknown_scores_do_not_assert_an_emotion():
    assert parse_emotion2vec({"labels": ["happy", "sad", "neutral"],
                             "scores": [.4, .3, .3]}).emotion == "NEUTRAL"
    assert parse_emotion2vec({"labels": ["其他/other", "happy"],
                             "scores": [.9, .1]}).emotion == "NEUTRAL"


@pytest.mark.parametrize("row", [
    {}, {"labels": ["happy"], "scores": []},
    {"labels": ["happy"], "scores": [float("nan")]},
    {"labels": ["happy"], "scores": [-.1]},
])
def test_malformed_model_output_is_rejected(row):
    with pytest.raises(ValueError):
        parse_emotion2vec(row)


async def test_primary_failure_latches_to_existing_backend():
    primary_calls, fallback_calls = [], []
    async def primary(pcm):
        primary_calls.append(pcm)
        raise RuntimeError("model unavailable")
    async def fallback(pcm):
        fallback_calls.append(pcm)
        return EmotionResult("HAPPY")
    provider = FallbackEmotion(SimpleNamespace(analyze=primary), SimpleNamespace(analyze=fallback))
    for pcm in (b"a", b"b"):
        assert (await provider.analyze(pcm)).emotion == "HAPPY"
    assert primary_calls == [b"a"]
    assert fallback_calls == [b"a", b"b"]


async def test_cancellation_does_not_trigger_fallback():
    async def primary(pcm):
        raise asyncio.CancelledError
    async def fallback(pcm):
        pytest.fail("Cancellation must not initiate new inference")
    provider = FallbackEmotion(SimpleNamespace(analyze=primary), SimpleNamespace(analyze=fallback))
    with pytest.raises(asyncio.CancelledError):
        await provider.analyze(b"audio")
    assert not provider.failed


async def test_sensevoice_concurrent_speakers_have_independent_buffers(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []
    class FakeASR:
        def __init__(self, **kwargs):
            self.audio = b""
        async def open(self):
            pass
        async def feed_audio(self, pcm):
            self.audio += pcm
        async def end_utterance(self):
            seen.append(self.audio)
            if len(seen) == 2:
                entered.set()
            await release.wait()
            return SimpleNamespace(emotion="HAPPY" if self.audio == b"alice" else "SAD")
        async def close(self):
            pass
    monkeypatch.setattr("echotwin.providers.asr.funasr_local.FunASRLocal", FakeASR)
    provider = SenseVoiceEmotion()
    tasks = [asyncio.create_task(provider.analyze(p)) for p in (b"alice", b"bob")]
    try:
        await asyncio.wait_for(entered.wait(), 1)
        release.set()
        results = await asyncio.gather(*tasks)
        assert [r.emotion for r in results] == ["HAPPY", "SAD"]
        assert seen == [b"alice", b"bob"]
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_bot_sidecar_does_not_block_and_preserves_speaker_identity():
    from echotwin.bot import VoiceAgentBot
    release = asyncio.Event()
    async def analyze(pcm):
        await release.wait()
        return EmotionResult("SAD" if pcm == b"alice" else "HAPPY")
    bot = SimpleNamespace(loop=asyncio.get_running_loop(),
                          _emotion_provider=SimpleNamespace(analyze=analyze))
    session = SimpleNamespace(last_emotion={})
    VoiceAgentBot._spawn_emotion_sidecar(bot, session, 1, b"alice")
    VoiceAgentBot._spawn_emotion_sidecar(bot, session, 2, b"bob")
    assert session.last_emotion == {}
    release.set()
    await asyncio.gather(*list(bot._sidecar_tasks))
    assert session.last_emotion == {1: "SAD", 2: "HAPPY"}


def test_configuration_can_select_new_backend_or_rollback():
    from echotwin.config import ASRCfg
    from echotwin.providers.emotion import make_emotion_provider, Emotion2vec
    default = ASRCfg()
    assert isinstance(make_emotion_provider(default), SenseVoiceEmotion)
    cfg = ASRCfg(emotion_provider="emotion2vec")
    provider = make_emotion_provider(cfg)
    assert isinstance(provider, FallbackEmotion)
    assert isinstance(provider.primary, Emotion2vec)
    assert isinstance(provider.fallback, SenseVoiceEmotion)
    with pytest.raises(ValueError):
        ASRCfg(emotion2vec={"min_confidence": 1.1})


async def test_cancelled_waiter_cannot_overlap_native_model_calls():
    import threading
    from echotwin.providers.emotion import Emotion2vec
    entered, release = threading.Event(), threading.Event()
    second_entered = threading.Event()
    calls = []
    def generate(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(2)
        else:
            second_entered.set()
        return [{"labels": ["happy"], "scores": [1.0]}]
    provider = Emotion2vec()
    provider._model = SimpleNamespace(generate=generate)
    first = asyncio.create_task(provider.analyze(b"\0" * 9600))
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(provider.analyze(b"\0" * 9600))
        await asyncio.sleep(.05)
        assert not second_entered.is_set()
        release.set()
        assert (await second).emotion == "HAPPY"
    finally:
        release.set()
        await asyncio.gather(*(t for t in (first, second) if t), return_exceptions=True)
