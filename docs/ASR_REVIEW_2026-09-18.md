# STT / ASR review and local comparison — 2026-09-18

Follow-up: the streaming text model remains unchanged, but emotion2vec+ Base
subsequently replaced SenseVoice as the configured emotion sidecar after A/B
testing. SenseVoice remains the fallback. See [emotion results](EMOTION_UPGRADE_2026-09-18.md).

Broader follow-up: [other STT model families](STT_ALTERNATIVES_2026-09-18.md)
reviews Nemotron 3.5, Moonshine Streaming, Qwen MLX, Fun-ASR-Nano and FireRedASR2.

Subsequent local testing: [11-configuration bilingual benchmark](STT_BENCHMARK_2026-09-18.zh.md)
now compares these families on human Mandarin, English and code-switching audio.
The decision below records the earlier two-Zipformer experiment, not the outcome
of this expanded evaluation. Production STT configuration is still unchanged.

## Current configuration

The effective saved persona is Hinata (`zh`). The factory selects the local streaming model `csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`. English personas select `csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26`. The inference runtime is separately pinned to **sherpa-onnx 1.13.2**. SenseVoice is the optional emotion sidecar / batch fallback, not the main streaming transcript source.

The model weights are indeed from 2023. Their age alone does not establish a speed problem: recognition runs while speech arrives, leaving only a small final decode after the endpoint.

## Current alternatives checked

- **2025 Chinese streaming Zipformer:** `csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30`, standard size, compatible transducer architecture. Downloaded the encoder/decoder/joiner/tokens into the Hugging Face cache and tested locally. Officially listed as Chinese; do not assume it preserves English words in mixed speech. [Official model instructions](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-transducer/zipformer-transducer-models.html#sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30-chinese).
- **Qwen3-ASR 0.6B / 1.7B (January 2026):** newer multilingual recognition candidates. The official Qwen toolkit's streaming interface currently uses vLLM; sherpa also documents a Qwen3-ASR export/deployment route. Neither is automatically interchangeable with this project's online transducer adapter. Not downloaded or benchmarked here, and published GPU throughput is not a Mac latency measurement. [Qwen source and streaming requirements](https://github.com/QwenLM/Qwen3-ASR), [sherpa Qwen3-ASR support](https://k2-fsa.github.io/sherpa/onnx/qwen3-asr/index.html).
- **sherpa-onnx 1.13.8:** current PyPI release, installed with matching `sherpa-onnx-core==1.13.8` into `/tmp/echotwin-sherpa-1.13.8` only. This avoids changing the application's environment. The historical macOS problem has an upstream report involving SME convolution in bundled ONNX Runtime; that report does not substitute for testing this machine. [Release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v1.13.8), [upstream regression report](https://github.com/k2-fsa/sherpa-onnx/issues/3791).

## Measurements on this Apple M5 Pro, 48 GiB Mac

Eight existing synthetic fixtures: short/medium/long Chinese, wake name, wake + question, Chinese mixed with “hello,” quiet audio, and added noise. Three repetitions per model/runtime = 24 decodes per row. These are **eight unique utterances**, not 24 independent speech samples. One unmeasured warmup per model. Each model runs separately, two CPU threads, 100 ms input blocks, production streaming resampler, and the same 400 ms synthetic-silence flush. The flush is computed immediately; it does not mean a 400 ms wall-clock wait.

| Runtime | Model | Final decode p50 | Final decode p90 | Median compute / audio duration | Exact fixture matches |
|---|---|---:|---:|---:|---:|
| 1.13.2 | 2023 bilingual | 12.3 ms | 16.3 ms | 0.028 | 6/8 |
| 1.13.2 | 2025 Chinese | 12.2 ms | 22.7 ms | 0.039 | 5/8 |
| 1.13.8 | 2023 bilingual | 12.6 ms | 16.9 ms | 0.029 | 6/8 |
| 1.13.8 | 2025 Chinese | 12.6 ms | 24.3 ms | 0.041 | 5/8 |

No empty transcripts. All three repetitions produced the same normalized transcripts, and both runtimes produced identical text for each model. Runtime comparisons were sequential, so small timing differences may reflect noise/order effects.

The extra mismatch with the 2025 model is spelling/language preservation: `HELLO现在几点了` becomes `哈喽现在几点了`. This preserves approximate meaning, but does not preserve the English word. Both models recognize the repeated wake name `一点点点` as `一点点`. Normalized character error is 3.45% versus 12.07%, heavily influenced by that single transliteration; this tiny set cannot establish a general accuracy ranking.

An additional saved English TTS clip was tested three times per runtime using the existing English model. Both runtimes produced the identical transcript `SOUNDS FIRM TELL ME A LITTLE MORE ABOUT YOUR DAY`, versus the synthesis prompt “That sounds fun! Tell me a little more about your day.” Because the actual generated audio has not been manually transcribed, this is a compatibility check, not a verified English accuracy benchmark. Final decode p50: 16.0 ms on 1.13.2, 17.2 ms on 1.13.8.

No realtime input pacing, concurrent speakers, CPU contention, or live Discord transport was included. `first_partial_audio_ms` in the raw results means the amount of audio consumed before the first nonempty partial; it is not wall-clock latency. The benchmark bypasses the provider's asynchronous scheduling but uses its resampling and decoder settings.

## Decision

**Keep the current STT model and runtime for now.** The tested newer Chinese model does not deliver the desired speed improvement and changes mixed-language output. The 1.13.8 isolated package works on these samples and passes **270 unit/integration/streaming-harness tests, with one live test deselected**, so it is no longer correct to assume every newer runtime is broken. However, there is no measured speed benefit requiring an immediate production update.

Qwen3-ASR 0.6B is a reasonable next accuracy experiment if recognition errors in real conversations are the main issue. Before choosing it, compare representative human Chinese/English/code-switching audio, names, noise, partial stability, finalization delay, and simultaneous speakers. Preserve partial transcripts needed by speculative LLM execution. The present measurements leave only ~12 ms of STT finalization to optimize; bigger speed wins require evaluating endpointing and earlier reliable partials, not simply replacing model weights.

## Reproduction

Script: `scripts/bench_asr_upgrade.py`. No paid API calls and no Discord connection. It only reads cached models and existing local audio.

```sh
.venv/bin/python scripts/bench_asr_upgrade.py --output data/benchmarks/asr-current.json
PYTHONPATH=/tmp/echotwin-sherpa-1.13.8 .venv/bin/python scripts/bench_asr_upgrade.py --output data/benchmarks/asr-candidate.json
PYTHONPATH=/tmp/echotwin-sherpa-1.13.8 .venv/bin/python -m pytest tests/unit tests/integration tests/harness/test_streaming_asr.py -q
```

Saved results are `data/benchmarks/2026-09-18-asr-1.13.2.json`, `2026-09-18-asr-1.13.8.json`, and the corresponding `asr-en-*` files. JSON includes model snapshot commits and runtime import paths. No production configuration, dependency pin, or installed application runtime was changed by this STT investigation.

## Emotion recognition is separate and remains enabled

`config.yaml` has `asr.emotion_sidecar: true`. The streaming Zipformer produces text; the configured emotion provider analyzes retained utterance audio in the background and stores an emotion label per speaker. The subsequent emotion upgrade selected emotion2vec, with SenseVoiceSmall as fallback. The consumer passes the latest completed cached label to the conversation model. Supported labels include HAPPY, SAD, ANGRY, NEUTRAL, FEARFUL, DISGUSTED, and SURPRISED; unknown labels fall back to NEUTRAL.

The reply does not wait for emotion inference. The cached result can belong to the current utterance, a previous utterance, or an older one depending on completion timing; there is no fixed one-turn delay or late injection into an active LLM request. It is an acoustic classification cue, not a definitive measurement of the speaker's emotional state. The persona prompt uses this cue to guide response style and optional Fish expression tags. Replacing streaming STT can preserve this design if the new adapter retains utterance PCM for the sidecar.
