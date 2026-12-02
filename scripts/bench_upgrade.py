"""Opt-in paid benchmark using effective persona, real providers and tools.

Does not connect to Discord or execute tools. Writes timings and generated
test replies (never credentials) to --output. Compare alternating candidates
to reduce order/network bias. First audio means a demuxed playable Opus packet.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import statistics
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from dotenv import load_dotenv
from loguru import logger
from echotwin.config import load_config
from echotwin.persona import load_persona, render_system_prompt
from echotwin.providers.factory import make_llm, make_tts
from echotwin.providers.llm.base import TextDelta, MessageEnd, ToolUseStart
from echotwin.audio.ogg_demux import OggDemuxer
from echotwin.tools.registry import ToolRegistry
from echotwin.tools.get_time import GetTime
from echotwin.tools.get_date import GetDate
from echotwin.tools.get_weather import GetWeather
from echotwin.utils.sentence_chunker import SentenceChunker, speakable

QUESTIONS = [
    "今天好累，陪我聊两句吧。", "周末下雨，你想做什么？",
    "我刚学会做蛋炒饭！", "你比较喜欢猫还是狗？",
    "Can you cheer me up in English?", "你觉得练习 English 最有趣的方法是什么？",
]
SENTENCES = ["[happy] 今天辛苦啦，先休息一下，我陪你聊聊天。",
             "That sounds fun! Tell me a little more about your day."]


def effective_config():
    load_dotenv(REPO / ".env")
    cfg = load_config(REPO / "config.yaml")
    runtime = REPO / "data/runtime_config.json"
    if runtime.exists():
        saved = json.loads(runtime.read_text())
        cfg.bot.active_persona = saved.get("active_persona", cfg.bot.active_persona)
        cfg.tts.fish_audio_stream.voice_id = saved.get(
            "voice_id_override", saved.get("voice_id", cfg.tts.fish_audio_stream.voice_id))
    persona = load_persona(REPO / "prompts/personas" / f"{cfg.bot.active_persona}.md")
    return cfg, persona


def summary(rows):
    result = {}
    for name in sorted({r["candidate"] for r in rows}):
        group = [r for r in rows if r["candidate"] == name]
        entry = {"runs": len(group), "errors": sum("error" in r for r in group)}
        for key in ("first_text_ms", "first_chunk_ms", "open_ms", "first_opus_ms", "total_ms"):
            values = sorted(r[key] for r in group if key in r)
            if values:
                entry[key] = {"n": len(values), "p50": round(statistics.median(values), 1),
                              "p90": round(values[min(len(values)-1, int(len(values)*.9))], 1)}
        result[name] = entry
    return result


async def close_provider(provider):
    close = getattr(provider, "close", None)
    if close:
        await close()


async def bench_llm(cfg, persona, runs, fresh_connections=False, compare_pooling=False):
    candidates = {}
    specs = ([("gpt-oss-pooled", "gpt-oss-120b", "low"), ("gpt-oss-fresh", "gpt-oss-120b", "low")]
             if compare_pooling else [("gpt-oss-120b", "gpt-oss-120b", "low"),
                                      ("qwen-3.8-27b", "qwen-3.8-27b", "none")])
    for name, model, effort in specs:
        variant = cfg.model_copy(deep=True)
        variant.llm.provider = "groq_chat"
        variant.llm.groq_chat.model = model
        variant.llm.groq_chat.reasoning_effort = effort
        if compare_pooling:
            variant.llm.groq_chat.reuse_connections = name.endswith("-pooled")
        candidates[name] = make_llm(variant)
    registry = ToolRegistry()
    registry.register(GetTime(default_timezone=cfg.tools.default_timezone))
    registry.register(GetDate(default_timezone=cfg.tools.default_timezone))
    registry.register(GetWeather(default_city=cfg.tools.get_weather.default_city))
    schema = registry.to_anthropic_tools()
    system = render_system_prompt(persona, persona.name, channel_name="benchmark", members_online=2,
                                  prompts_dir=REPO / "prompts")
    rows = []
    try:
        for i in range(runs + 2):
            tool_case = i >= runs
            question = (["请用工具告诉我现在几点。", "Please check the weather in Boston."][i-runs]
                        if tool_case else QUESTIONS[i % len(QUESTIONS)])
            for name in (list(candidates) if i % 2 == 0 else list(reversed(candidates))):
                provider = candidates[name]
                if fresh_connections or name.endswith("-fresh"):
                    await close_provider(provider)
                row = {"candidate": name, "run": i, "tool_case": tool_case}
                t0 = time.perf_counter()
                chunker, full, calls = SentenceChunker(), "", []
                try:
                    async with asyncio.timeout(15):
                        async with aclosing(provider.stream_chat(system, [{"role": "user", "content":
                            json.dumps({"speaker": "Tester", "emotion": "NEUTRAL", "content": question}, ensure_ascii=False)}], tools=schema)) as stream:
                            async for event in stream:
                                elapsed = (time.perf_counter()-t0)*1000
                                if isinstance(event, TextDelta):
                                    full += event.text
                                    row.setdefault("first_text_ms", elapsed)
                                    if any(speakable(c) for c in chunker.feed(event.text)):
                                        row.setdefault("first_chunk_ms", elapsed)
                                elif isinstance(event, ToolUseStart):
                                    calls.append(event.name)
                                elif isinstance(event, MessageEnd):
                                    row.update(stop=event.stop_reason, input_tokens=event.input_tokens,
                                               output_tokens=event.output_tokens)
                    if speakable(chunker.flush()):
                        row.setdefault("first_chunk_ms", (time.perf_counter()-t0)*1000)
                    if not full.strip() and not calls:
                        row["error"] = "empty_completion"
                    row.update(reply=full, tools=calls)
                except Exception as exc:
                    # Don't persist API error bodies: they may contain account details.
                    row["error"] = type(exc).__name__
                row["total_ms"] = (time.perf_counter()-t0)*1000
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        for provider in candidates.values():
            await close_provider(provider)
    return rows


async def bench_arbiter(cfg, host="groq"):
    from echotwin.providers.llm.groq import GroqProvider
    from echotwin.pipeline.arbiter import arbitrate
    from echotwin.pipeline.organic import hard_verdict, OrganicContext

    def context(case):
        c = case["context"]
        return OrganicContext(wake_words=["Hinata", "雏田老师", "Hinata宝宝", "宝宝", "老师"],
            in_window=c["in_window"], solo=c["solo"], last_bot_text=c["last_bot_text"],
            last_speaker_was_bot=c["last_speaker_was_bot"], others_present=c["others_present"],
            clarify_pending=c["last_bot_text"].startswith("诶,是在叫我吗"))

    # Replay every gray-zone golden case. Hard verdicts do not call a model
    # in production, so they must not artificially inflate LLM accuracy.
    golden = [json.loads(line) for line in (REPO / "tests/fixtures/addressee_golden.jsonl").read_text().splitlines() if line.strip()]
    cases = [c for c in golden if hard_verdict(c["utterance"], context(c)) is None]
    rows = []
    settings = ([("gpt-oss-120b", "low"), ("qwen-3.8-27b", "none")] if host == "cerebras"
                else [("openai/gpt-oss-20b", "low"), ("openai/gpt-oss-120b", "low")])
    api_key = cfg.llm.groq_chat.api_key if host == "cerebras" else cfg.llm.groq.api_key
    url = (cfg.llm.groq_chat.base_url if host == "cerebras"
           else "https://api.groq.com/openai/v1/chat/completions")
    providers = {name: GroqProvider(api_key=api_key, model=name, base_url=url,
                                  max_tokens=512, reasoning_effort=effort)
                 for name, effort in settings}
    failures = dict.fromkeys(providers, 0)
    try:
        for i, case in enumerate(cases):
            ctx = context(case)
            for name in (list(providers) if i % 2 == 0 else list(reversed(providers))):
                if failures[name] >= 3:
                    continue  # Stop on persistent provider failure/rate limits.
                t0 = time.perf_counter()
                verdict = await arbitrate(providers[name], bot_name="Hinata", speaker=case["speaker"],
                    utterance=case["utterance"], room_lines=case["context"].get("room_lines", []),
                    last_bot_reply=ctx.last_bot_text, last_addressee=case["context"].get("last_addressee"),
                    in_window=ctx.in_window, clarify_pending=ctx.clarify_pending, timeout=1.5)
                row = {"candidate": name, "id": case["id"], "expected": case["expected"],
                       "actual": verdict[0].value if verdict else None,
                       "total_ms": (time.perf_counter()-t0)*1000}
                if verdict is None:
                    row["error"] = "arbiter_failed_or_timed_out"
                    failures[name] += 1
                else:
                    failures[name] = 0
                rows.append(row)
                print(json.dumps(row), flush=True)
    finally:
        for provider in providers.values():
            await provider.close()
    return rows


async def bench_tts(cfg, persona, runs, output):
    rows = []
    for i in range(runs):
        for model in (["s2-pro", "s2.1-pro"] if i % 2 == 0 else ["s2.1-pro", "s2-pro"]):
            variant = cfg.model_copy(deep=True)
            variant.tts.fish_audio_stream.model = model
            tts = make_tts(variant, voice_id=variant.tts.fish_audio_stream.voice_id or persona.voice_id,
                           persona=persona)
            row = {"candidate": model, "run": i}
            chunks, count = [], 0
            demux = OggDemuxer()
            t0 = time.perf_counter()
            try:
                async with asyncio.timeout(20):
                    await tts.open()
                    row["open_ms"] = (time.perf_counter()-t0)*1000
                    pushed = time.perf_counter()
                    await tts.push_text(SENTENCES[i % len(SENTENCES)])
                    await tts.flush()
                    await tts.end_turn()
                    async for chunk in tts.packets():
                        chunks.append(chunk)
                        demux.feed(chunk)
                        for packet in demux.packets():
                            if packet:
                                count += 1
                                row.setdefault("first_opus_ms", (time.perf_counter()-pushed)*1000)
                    if not count or tts.last_error:
                        row["error"] = "no_audio_or_protocol_error"
                    row["packets"] = count
                    if i < 2 and count:
                        (output.parent / f"{model}-sample-{i}.ogg").write_bytes(b"".join(chunks))
            except Exception as exc:
                row["error"] = type(exc).__name__
            finally:
                await tts.close()
            row["total_ms"] = (time.perf_counter()-t0)*1000
            rows.append(row)
            print(json.dumps(row), flush=True)
    return rows


async def bench_pipeline(cfg, persona, runs):
    """LLM request + parallel TTS open -> playable Opus; excludes ASR/Discord.

    Both candidates use the corrected token budget and current chunker, so
    this isolates the TTS model in a streaming conversation, not all changes.
    """
    rows = []
    llm = make_llm(cfg)
    system = render_system_prompt(persona, persona.name, channel_name="benchmark",
                                  members_online=2, prompts_dir=REPO / "prompts")
    registry = ToolRegistry()
    registry.register(GetTime(default_timezone=cfg.tools.default_timezone))
    registry.register(GetDate(default_timezone=cfg.tools.default_timezone))
    registry.register(GetWeather(default_city=cfg.tools.get_weather.default_city))
    try:
        for i in range(runs):
            for model in (["s2-pro", "s2.1-pro"] if i % 2 == 0 else ["s2.1-pro", "s2-pro"]):
                variant = cfg.model_copy(deep=True)
                variant.tts.fish_audio_stream.model = model
                tts = make_tts(variant, voice_id=variant.tts.fish_audio_stream.voice_id or persona.voice_id,
                               persona=persona)
                row = {"candidate": model, "run": i, "packets": 0}
                t0 = time.perf_counter()
                opened = asyncio.create_task(tts.open())
                async def drain():
                    await opened
                    demux = OggDemuxer()
                    async for chunk in tts.packets():
                        demux.feed(chunk)
                        for packet in demux.packets():
                            if packet:
                                row["packets"] += 1
                                row.setdefault("first_opus_ms", (time.perf_counter()-t0)*1000)
                drained = asyncio.create_task(drain())
                try:
                    async with asyncio.timeout(20):
                        chunker = SentenceChunker()
                        message = json.dumps({"speaker": "Tester", "emotion": "NEUTRAL",
                            "content": QUESTIONS[i % len(QUESTIONS)]}, ensure_ascii=False)
                        async with aclosing(llm.stream_chat(system, [{"role": "user", "content": message}],
                                                            tools=registry.to_anthropic_tools())) as stream:
                            async for event in stream:
                                if isinstance(event, TextDelta):
                                    row.setdefault("first_text_ms", (time.perf_counter()-t0)*1000)
                                    for sentence in chunker.feed(event.text):
                                        if speakable(sentence):
                                            row.setdefault("first_chunk_ms", (time.perf_counter()-t0)*1000)
                                            await opened
                                            await tts.push_text(sentence)
                                            await tts.flush()
                                elif isinstance(event, MessageEnd):
                                    row["stop"] = event.stop_reason
                        await opened
                        remainder = chunker.flush()
                        if speakable(remainder):
                            await tts.push_text(remainder)
                            await tts.flush()
                        await tts.end_turn()
                        await drained
                        if not row["packets"] or tts.last_error:
                            row["error"] = "no_audio_or_protocol_error"
                except Exception as exc:
                    row["error"] = type(exc).__name__
                finally:
                    for task in (opened, drained):
                        task.cancel()
                    await asyncio.gather(opened, drained, return_exceptions=True)
                    await tts.close()
                row["total_ms"] = (time.perf_counter()-t0)*1000
                rows.append(row)
                print(json.dumps(row), flush=True)
    finally:
        await close_provider(llm)
    return rows


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=6)
    parser.add_argument("--stage", choices=["llm", "tts", "pipeline", "arbiter", "all"], default="all")
    parser.add_argument("--fresh-connections", action="store_true")
    parser.add_argument("--compare-pooling", action="store_true")
    parser.add_argument("--arbiter-host", choices=["groq", "cerebras"], default="groq")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.runs <= 100:
        parser.error("--runs must be 1..100")
    logger.remove()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cfg, persona = effective_config()
    result = {"persona": persona.id, "fresh_connections": args.fresh_connections,
              "max_tokens": cfg.llm.groq_chat.max_tokens, "temperature": cfg.llm.groq_chat.temperature,
              "rows": []}
    if args.stage in ("llm", "all"):
        result["rows"].extend(await bench_llm(cfg, persona, args.runs, args.fresh_connections, args.compare_pooling))
    if args.stage == "arbiter":
        result["rows"].extend(await bench_arbiter(cfg, args.arbiter_host))
    if args.stage == "pipeline":
        result["rows"].extend(await bench_pipeline(cfg, persona, args.runs))
    if args.stage in ("tts", "all"):
        result["rows"].extend(await bench_tts(cfg, persona, args.runs, args.output))
    # Ordinary chat and tool calls have different latency distributions.
    result["summary"] = summary([r for r in result["rows"] if not r.get("tool_case")])
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps(result["summary"], indent=2), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
