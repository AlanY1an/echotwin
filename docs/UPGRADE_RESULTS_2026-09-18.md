# EchoTwin speed upgrade results — 2026-09-18

Implemented locally after the upgrade proposal. The bot has **not** been launched or restarted, and no live Discord call was made. Configuration changes take effect on the next start. Results below are small deployment-specific samples, not latency guarantees.

## Enabled changes

- **DAVE:** pin and install `davey==0.1.6` (previously 0.1.5). Preserve existing receive/decryption patches. Upstream describes libdave parity and reliability fixes; this is not evidence of lower conversational latency. [Release](https://github.com/Snazzah/davey/releases/tag/py-0.1.6), [implementation fixes](https://github.com/Snazzah/davey/pull/17).
- **Voice:** `s2.1-pro`, same effective Hinata voice ID and `latency: low`, in local `config.yaml` and the example. Fish supports this model in the existing streaming API. [Models](https://docs.fish.audio/developer-guide/models-pricing/models-overview), [WebSocket API](https://docs.fish.audio/api-reference/endpoint/websocket/tts-live).
- **Main brain:** retain Cerebras `gpt-oss-120b`, low reasoning. Remove duplicate YAML settings that silently replaced `max_tokens: 800` with 100 and temperature 0.7 with 0.0. Baseline truncated 2/6 replies; corrected-budget comparison completed 12/12. The config loader now rejects duplicate keys.
- **First speech chunk:** recognize full-width Chinese punctuation; avoid cutting inside bracketed voice cues or English words. The 16-character first-chunk threshold counts visible text rather than voice tags.
- **Endpoint polling:** local/example tick 100 → 20 ms. Local silence threshold stays 500 ms. This reduces polling granularity; an actual mouth-to-ear saving has not been measured.
- **Retry bounds:** at most one short retry, reject body-advertised waits over one second, and a configurable 12-second request deadline. Exhausted calls still use the existing error handling; there is no new backup conversation model.
- **Accounting:** distinguish Cerebras and Groq costs by endpoint, add current rates, warn on unknown price keys, and close provider-owned connections at shutdown. [Cerebras GPT-OSS rates](https://inference-docs.cerebras.ai/models/openai-oss), [Qwen rates](https://inference-docs.cerebras.ai/models/qwen-3.8-27b), [Groq models/rates](https://console.groq.com/docs/models).

## Important multiplayer decision

The configured `qwen/qwen3-32b` returned HTTP **404**, `model_not_found`, using this account. Previously each gray-zone request could fail before invoking `classify()`.

Local/example config now explicitly uses `gray_zone: heuristic` and no dedicated arbiter. This invokes the **existing fallback directly**, avoiding the failed network request. Wake-word handling, conversation windows, open-floor handling, and the fallback rules themselves are unchanged. This does not establish that heuristic judging is better at resolving real conversations; it removes a broken dependency from the present path. The unused example arbiter configuration names a supported GPT-OSS model instead of the unavailable Qwen model.

Two Cerebras arbitration candidates were evaluated on the 58 gray-zone entries of the 73-case golden fixture (hard decisions excluded). Neither earned an unconditional rollout:

- Original prompt, GPT-OSS: 0/58 failures, 199.9 ms median; rejected 5/18 intended accept cases and accepted 2/28 intended rejects.
- Original prompt, Qwen 3.8: 1/58 failures, 193.2 ms median; rejected 1/18 intended accepts and accepted 3/28 intended rejects, plus one reject became open-floor.
- A second prompt trial added explicit guidance for denial and acknowledgment handling. GPT-OSS missed 6/18 intended accepts. Qwen had 6/58 failures/timeouts and rejected a clarification case. Those prompt edits were reverted.

The historical fixture lacks recent room dialogue and last-addressee identity, so this is an incomplete proxy for real multiplayer quality. Mention/reject also differ as labels while both remain silent with the current mention rate of zero. Do not present these tests as proof of live-room accuracy. Re-enable semantic arbitration only after representative recorded-room evaluation and a live smoke test.

## Measured latency

All times are milliseconds. Candidates alternate order, use the effective runtime persona/voice, and run on this Mac/network. Percentiles are descriptive empirical values. Ordinary chat excludes the separate two tool-call cases. Those tool cases selected time/weather correctly on both main-model candidates; tools were not executed.

| Experiment | Candidate | N | p50 | p90 | Errors |
|---|---|---:|---:|---:|---:|
| Main LLM first speakable chunk, corrected budget | GPT-OSS 120B | 12 | 259.1 | 327.2 | 0 |
| Same comparison | Qwen 3.8 27B | 12 | 301.0 | 394.3 | 0 |
| Connection A/B, GPT-OSS first speakable chunk | Fresh connection | 20 | 252.0 | 309.9 | 0 |
| Same comparison | Reused connection | 20 | 303.9 | 425.2 | 0 |
| Text push → first playable Opus packet | Fish S2 | 20 | 195.6 | 291.5 | 0 |
| Same fixed texts and voice | Fish S2.1 | 20 | 176.4 | 210.5 | 0 |
| LLM request → first playable Opus, parallel TTS open | GPT-OSS + S2 | 12 | 504.2 | 783.6 | 0 |
| Same streaming benchmark | GPT-OSS + S2.1 | 12 | 504.7 | 583.8 | 0 |

The isolated TTS test improved median startup by about **10%**, p90 by **28%**. In the combined streaming test, the median was essentially unchanged, while p90 was about **25% lower**. LLM response text and network timing vary between paired calls; these results do not isolate a guaranteed overall improvement. Total generation p90 was higher for S2.1 in that combined sample (2630 vs 1863 ms), partly with different generated reply lengths. First audio, not whole-response generation, was the optimization target.

Keep main-LLM connection pooling **disabled**: it was slower here. The reusable HTTP implementation remains opt-in for other endpoints; the optional dedicated arbiter can reuse connections.

The TTS-only measurement starts **after WebSocket open**, whereas the combined measurement starts before LLM request and concurrent TTS open. Both detect real demuxed Opus payload, not just an Ogg header. Neither includes microphone capture, endpoint silence, ASR, arbitration, Discord transport, or playback buffers. The combined benchmark exercises provider streaming rather than the complete production bot/tools/cancellation path.

## Verification and artifacts

- Unit + integration suite: **268 passed, 1 live test deselected**.
- Upstream davey session tests plus this project's DAVE/reader tests: **34 passed** (overlaps the project suite; do not add the counts).
- `git diff --check`: clean.
- Refreshed the editable EchoTwin installation after updating its DAVE pin. `pip check` still reports an existing `voice-agent 0.1.0` package requiring missing `deepgram-sdk`; EchoTwin's current manifest does not require it. This unrelated legacy environment issue remains, so the environment-wide dependency check is not clean.
- Installed: discord.py 2.7.1, discord-ext-voice-recv 0.5.2a179, davey 0.1.6. ASR remains sherpa-onnx 1.13.2 because this project documents a macOS regression in the newer release.
- No live DAVE handshake/reconnect/participant-change test. No human evaluation of voice identity, prosody, or interruption. Saved S2/S2.1 Chinese and English samples are under `data/benchmarks/`.
- Paid benchmarks call providers directly; their charges are **not** written into the bot's usage database.

Raw local results (ignored by Git):

- `data/benchmarks/2026-09-18-baseline.json`
- `data/benchmarks/2026-09-18-pooled.json`
- `data/benchmarks/2026-09-18-pooling-ab.json`
- `data/benchmarks/2026-09-18-tts-ab.json`
- `data/benchmarks/2026-09-18-pipeline.json`
- `data/benchmarks/2026-09-18-arbiter-cerebras.json`
- `data/benchmarks/2026-09-18-arbiter-revised.json`

Re-run explicitly (incurs API charges):

```sh
.venv/bin/python scripts/bench_upgrade.py --stage pipeline --runs 12 --output data/benchmarks/pipeline-rerun.json
.venv/bin/python scripts/bench_upgrade.py --stage llm --compare-pooling --runs 20 --output data/benchmarks/pool-rerun.json
.venv/bin/python scripts/bench_upgrade.py --stage tts --runs 20 --output data/benchmarks/tts-rerun.json
```

The earlier proposal is research context; this report supersedes its untested recommendations. Roll back voice choice by setting `tts.fish_audio_stream.model: s2-pro`, or polling by setting `bot.endpoint_tick_ms: 100`. These do not require reverting the duplicate-key fix. DAVE rollback requires changing its pin and reinstalling the editable package. Do not restore the unavailable arbiter model as a working configuration.
