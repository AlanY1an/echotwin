# Other STT models — research, 2026-09-18

This expands the earlier Zipformer comparison to other model families. This is a documentation and compatibility review, **not a local benchmark of these candidates**. No application configuration or installed dependencies changed in this review. Recommendations below are engineering judgments for the M5 Pro / 48 GiB Discord application, not established accuracy rankings.

Follow-up: the user subsequently authorized testing the shortlist. See the
[completed local comparison](STT_BENCHMARK_2026-09-18.zh.md) for 11 configurations,
human bilingual/code-switching samples and paced streaming checks. That measured
comparison supersedes the provisional testing priorities below.

## Suggested shortlist

| Candidate | Why test it | Integration and evaluation constraints |
| --- | --- | --- |
| Nemotron 3.5 ASR Streaming 0.6B | Native incremental streaming; English and Mandarin; potential replacement for the bilingual recognizer. | New adapter/runtime needed. Evaluate language prompting and within-utterance Chinese/English switching explicitly. |
| Moonshine Streaming | Lightweight models and a Python/macOS runtime; promising for speed and multiple speakers. | Language-specific checkpoints: English Small/Medium, Mandarin Tiny. Bilingual recognition is not established by separate language support. |
| Qwen3-ASR 0.6B, then 1.7B | Multilingual accuracy candidate with a community Python MLX implementation. | Tune streaming chunks and finalization; larger models and refinement may delay replies. |
| Fun-ASR-Nano-2512 | Chinese, English, Japanese; hotwords make names and wake phrases worth testing. | Choose the exact runtime/checkpoint. A VAD/WebSocket service does not alone prove incremental recognition with low finalization delay. |
| FireRedASR2-AED | Chinese, English, dialects and code-switching accuracy comparison. | Reviewed usage centers on file/segment inference; streaming VAD is distinct from streaming ASR. Lower priority for a speed-first replacement. |

## Source findings

**Nemotron:** NVIDIA documents configurable 80–1120 ms chunks. Mandarin is in its broad-coverage tier; English is in the transcription-ready tier. Of the advertised 40 locales, eight require adaptation, so do not describe all 40 as equally ready. Chunk size is not end-to-end response latency. [NVIDIA model card](https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b).

NVIDIA now also publishes a native local runtime with macOS installation and realtime WebSocket transcription; its exact Mac backend and streaming configuration should be checked before a trial. [NeMo-Speech.cpp](https://github.com/NVIDIA/NeMo-Speech.cpp).

Community Apple implementations differ. speech-swift documents Core ML and MLX streaming, 320 ms bundle geometry, and per-session state with serialized shared-model inference. Its MLX path currently lacks the Core ML word-boosting feature. [Implementation documentation](https://github.com/soniqo/speech-swift/blob/main/docs/inference/nemotron-asr-streaming.md). FluidInference's separate CoreML card recommends a 2240 ms tier for throughput, lists a lower 560 ms tier with tradeoffs, and currently mentions contacting the maintainer for access. Do not use its throughput figures to promise subsecond replies or assume unrestricted downloads. [Conversion card](https://huggingface.co/FluidInference/Nemotron-3.5-ASR-Streaming-Multilingual-0.6b-CoreML).

**Moonshine:** current models include English Small Streaming (123M), Medium Streaming (245M), and Mandarin Tiny Streaming (34M). These streaming models use MIT licensing; legacy non-English non-streaming models have different terms. [Available models](https://moonshine-voice.readthedocs.io/en/latest/models/available-models/). Published error scores span different datasets and inference modes, including whole-utterance evaluation of streaming-capable models. They cannot establish the winner for live Discord audio. [Evaluation methodology](https://moonshine-voice.readthedocs.io/en/latest/models/accuracy/).

**Qwen:** the official toolkit's vLLM streaming path is not the only deployment possibility. The independent Python MLX implementation supports incremental KV-cache reuse and configurable finalization, but documents a default 2-second chunk. Benchmark smaller chunks and final text corrections before integrating. [Official model toolkit](https://github.com/QwenLM/Qwen3-ASR), [community MLX implementation](https://github.com/moona3k/mlx-qwen3-asr). This updates the earlier review's Mac deployment discussion; it does not establish faster local performance.

**Fun-ASR-Nano:** current maintainer documentation includes hotwords, checkpoint-specific languages, Transformers, vLLM and llama.cpp/GGUF deployment paths. Existing project FunASR installation is not evidence those newer paths work unchanged. Test in isolation. [Maintainer repository](https://github.com/QwenAudio/Fun-ASR).

**FireRed:** the released AED model supports Chinese/English/code-switching. Its accuracy claims are author-reported and its advertised TensorRT speedup was measured on NVIDIA H20, not this Mac. [Official repository](https://github.com/FireRedTeam/FireRedASR2S).

**Parakeet TDT v3:** its 25 supported languages are European languages; Mandarin is absent. This particular checkpoint is an English-persona candidate, not a replacement for the current bilingual setup. This does not imply all NVIDIA Parakeet variants lack Mandarin. [Official checkpoint card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3).

## Proposed comparison

Start with Nemotron for native multilingual streaming, Moonshine for lightweight streaming, and Qwen 0.6B for the multilingual accuracy alternative. Use the same human Chinese, English and mixed-language recordings, including short replies, names, wake phrases, noise and silence. Keep existing synthetic fixtures as regressions only. Measure:

- Actual paced audio: first partial, first stable useful text, and last voiced sample to final transcript, including endpoint waiting.
- Final text error and name/wake-phrase preservation; partial revisions and false text on silence.
- Warm and cold execution, memory, and contention across simultaneous speaker sessions.
- Reply latency through the existing LLM/TTS pipeline after the ASR comparison, with matched endpoint settings and inputs.

Keep the current Zipformer as baseline and rollback. Its previous approximately 12 ms result measured final decoder compute only, excluding endpoint silence, earlier audio/context accumulation, async scheduling and Discord transport. It cannot be compared directly with a new model's advertised streaming chunk size.

Emotion remains a separate background provider (emotion2vec with SenseVoice fallback). Changing STT does not require a second transcription pass or waiting for emotion; any new adapter must retain utterance PCM for that provider.
