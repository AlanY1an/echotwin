# Emotion sidecar upgrade — 2026-09-18

## Decision and integration

Local `config.yaml` and `config.example.yaml` now select **emotion2vec+ Base** for background emotion analysis. Streaming Zipformer still supplies the transcript. No conversation/TTS model was changed in this step, and the bot was not launched or connected to Discord.

The replacement is a dedicated audio emotion classifier, not a second transcript generator. It uses the existing FunASR dependency, with model files pinned to `emotion2vec/emotion2vec_plus_base` revision `b318240bfe67db81a8c572ecb37ce9c3759b81c9`. Its checkpoint is approximately 1.1 GB on disk and is already cached locally. The provider first tries the local cache, so a cached installation works offline. The model downloader also prefetches it for new installations. [Official model card](https://huggingface.co/emotion2vec/emotion2vec_plus_base).

The backend reads labels by name, supports the project's seven emotion categories, and maps unknown classes or a top score below 0.5 to NEUTRAL. Scores are classifier scores, not calibrated probabilities; some wrong predictions in this test had scores near 1.0. This threshold was set before the comparison and was not tuned against the test labels.

If loading/inference/parsing raises an exception, it automatically uses SenseVoice for the current request and subsequent requests until restart. Cancellation does not trigger fallback. Manual rollback: set `asr.emotion_provider: sensevoice` and restart. Existing configurations without the new setting retain SenseVoice for compatibility.

Per-request immutable audio avoids sharing a mutable PCM buffer between speakers. Native emotion2vec inference is serialized even when an awaiting task is cancelled. The main transcript, prompt structure, and seven-label emotion vocabulary are preserved.

**This does not introduce a same-utterance emotion barrier.** LLM requests still use the latest completed emotion result; they do not wait for this utterance's analysis, and no late message is injected into an active generation. Faster analysis can reduce lag and CPU use, but it is not a measured sixfold improvement in conversational latency.

## Paired CPU comparison

Apple M5 Pro, 48 GiB memory; Python 3.11, FunASR 1.3.14, PyTorch 2.13.0. Both backends used CPU and the actual production emotion adapters, including 48 kHz PCM -> 16 kHz resampling. Model loading was excluded after one warmup. Candidates alternated order for each clip and were not run simultaneously.

A fixed seed (`20260918`) selected 10 clips per available emotion from two pinned public test splits:

- **Chinese:** 40 clips, four labels (angry/happy/neutral/sad), two speakers, 2.51–5.95 seconds. [ESD-derived split](https://huggingface.co/datasets/zhan7721/cn-esd-5fold-0), revision `af4fdfbc5a3b1eeaca29a36c18c3fb34f05b4023`; [original ESD project](https://github.com/HLTSingapore/Emotional-Speech-Data).
- **English:** 60 clips, six labels (adds fear/disgust), 43 speakers, 1.60–3.90 seconds. [CREMA-D mirror](https://huggingface.co/datasets/confit/cremad-parquet), revision `5a54051429170cc5b484cd7f715dfcb5fdf12195`; [original dataset](https://github.com/CheyneyComputerScience/CREMA-D).

| Backend | Chinese label matches | English label matches | Combined matches | Warm p50 | Warm p90 |
|---|---:|---:|---:|---:|---:|
| Existing SenseVoice path | 37/40 | 10/60 | 47/100 | 523.3 ms | 546.3 ms |
| emotion2vec+ Base | 40/40 | 54/60 | 94/100 | 82.3 ms | 115.6 ms |

No backend failures in 200 measured calls. The emotion stage's median processing time fell by **84.3%**, approximately **6.4x** faster. Chinese-only medians were 528.8 -> 104.9 ms; English-only medians were 519.0 -> 73.6 ms.

The SenseVoice production adapter produced NEUTRAL for all 60 English clips. A separate raw-output spot check of one English clip per class returned `<|EMO_UNKNOWN|>` in every case; the existing parser maps that tag to NEUTRAL. The low English label agreement is therefore a limitation of this installed SenseVoice path on these samples, not proof that all SenseVoice models cannot recognize English emotions.

The new classifier's six mismatches were five fear/sad-related cases and one disgust case. One score below 0.5 was mapped to NEUTRAL; aggregate correctness was unchanged from raw top-class scoring.

## Limits of these numbers

These are small, **acted-emotion public datasets**, and overlap with either model's training data is unknown. They are not a blind, speaker-disjoint deployment evaluation. Chinese coverage is only two speakers and four classes; neither split tests surprised speech here. No mixed-language, sarcasm, natural multiplayer, packet-loss, or simultaneous-inference benchmark was performed. Treat 94/100 as agreement with this selected dataset's labels, not a claimed 94% accuracy on the user's Discord calls.

Warm timing excludes model loading, queueing, and contention from the full bot. A separate production-factory smoke test took about 3.7 seconds on its first call (Python imports + cached model load + inference) and 65 ms on the second short clip. The paired run's load timings are not directly comparable because SenseVoice ran first and imported shared libraries.

## Verification and reproduction

- **282 tests passed; one live test deselected**: unit, integration, and streaming ASR harness.
- Tests cover labels/scores, malformed output, uncertain/unknown classes, fallback latching, cancellation, concurrent speaker buffers, nonblocking bot sidecar behavior, and serialization of native calls after cancellation.
- Actual configured provider loaded and inferred successfully with `HF_HUB_OFFLINE=1`.
- Injecting a primary failure successfully invoked the real local SenseVoice fallback and latched it for subsequent calls.
- `git diff --check` and Python compilation passed. No new production package dependency was installed. PyArrow was installed into a temporary directory solely to read benchmark datasets.
- Both models may return imperfect emotion cues. The model weights and benchmark audio live in the local Hugging Face cache, not the repository.

Raw per-clip results and source IDs: `data/benchmarks/2026-09-18-emotion-ab.json` (ignored by Git). Script: `scripts/bench_emotion.py`.

```sh
.venv/bin/python -m pip install --no-deps --target /tmp/echotwin-emotion-bench-deps pyarrow
PYTHONPATH=/tmp/echotwin-emotion-bench-deps .venv/bin/python scripts/bench_emotion.py \
  --per-class 10 --output data/benchmarks/emotion-rerun.json
```

This benchmark downloads the pinned public data if needed and runs locally; it makes no paid API calls. No participant recordings were uploaded. The bot must be restarted to use the new configured backend; live Discord behavior remains to be checked.
