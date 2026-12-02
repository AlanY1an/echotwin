"""Offline, free ASR model/runtime comparison; never changes bot settings.

Run with the current Python or PYTHONPATH pointing at an isolated sherpa
installation. Models must already be cached (no downloads during timing).
Feeds 100ms chunks without wall-clock pacing. RTF is compute/audio duration;
first_partial_audio_ms is audio consumed, NOT wall-clock recognition latency.
Eight existing synthetic fixtures are a smoke test, not a speech benchmark.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import numpy as np
import soundfile as sf
import sherpa_onnx
from huggingface_hub import snapshot_download
from echotwin.audio.resampler import Resampler

MODELS = {
    'bilingual-2023': ('csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20',
        ['encoder-epoch-99-avg-1.int8.onnx', 'decoder-epoch-99-avg-1.onnx', 'joiner-epoch-99-avg-1.int8.onnx']),
    'chinese-2025': ('csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30',
        ['encoder.int8.onnx', 'decoder.onnx', 'joiner.int8.onnx']),
    'english-2023': ('csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26',
        ['encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx',
         'decoder-epoch-99-avg-1-chunk-16-left-128.onnx',
         'joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx']),
}
REFERENCES = {'short': '你好', 'medium': '现在几点了',
    'long': '今天天气怎么样我想出门跑步顺便买点东西', 'wake_only': '一点点点',
    'wake_query': '一点点点现在几点', 'code_switch': 'hello现在几点了',
    'quiet': '现在几点了', 'noisy': '现在几点了'}


def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).lower() if c.isalnum())


def distance(a, b):
    previous = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(current[-1]+1, previous[j]+1, previous[j-1]+(x != y)))
        previous = current
    return previous[-1]


def decode(recognizer, pcm):
    stream = recognizer.create_stream()
    resampler = Resampler(48000, 16000)
    times = []
    first = None
    t0 = time.perf_counter()
    # Use the production streaming resampler and its normal unflushed tail.
    for offset in range(0, len(pcm), 4800):
        started = time.perf_counter()
        chunk = pcm[offset:offset+4800]
        audio = resampler.feed(chunk.tobytes())
        if audio:
            samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768
            stream.accept_waveform(16000, samples)
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
        times.append((time.perf_counter()-started)*1000)
        if first is None and recognizer.get_result(stream).strip():
            first = (offset+len(chunk))/48
    final_start = time.perf_counter()
    stream.accept_waveform(16000, np.zeros(6400, dtype=np.float32))
    stream.input_finished()
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    return {'text': recognizer.get_result(stream),
        'first_partial_audio_ms': first,
        'tail_ms': (time.perf_counter()-final_start)*1000,
        'compute_ms': (time.perf_counter()-t0)*1000,
        'chunk_p90_ms': sorted(times)[min(len(times)-1, int(len(times)*.9))]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--runs', type=int, default=3)
    p.add_argument('--model', choices=[*MODELS, 'all'], default='all')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--english-audio', type=Path,
        help='Optional saved TTS clip: That sounds fun! Tell me a little more about your day.')
    args = p.parse_args()
    if not 1 <= args.runs <= 20:
        p.error('--runs must be 1..20')
    if args.model == 'english-2023' and not args.english_audio:
        p.error('--model english-2023 requires --english-audio')
    rows = []
    for name, (repo, files) in MODELS.items():
        if args.model not in ('all', name):
            continue
        if name == 'english-2023' and not args.english_audio:
            continue
        references = ({'english': 'That sounds fun! Tell me a little more about your day.'}
                      if name == 'english-2023' else REFERENCES)
        directory = Path(snapshot_download(repo, local_files_only=True,
                                           allow_patterns=[*files, 'tokens.txt']))
        r = sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(directory/'tokens.txt'),
            encoder=str(directory/files[0]), decoder=str(directory/files[1]),
            joiner=str(directory/files[2]), num_threads=2, sample_rate=16000, feature_dim=80)
        audio = {}
        for tag in references:
            path = args.english_audio if tag == 'english' else ROOT/'tests/harness/fixtures'/f'{tag}.wav'
            pcm, sr = sf.read(path, dtype='int16')
            assert sr == 48000 and pcm.ndim == 1
            audio[tag] = pcm
        decode(r, audio[next(iter(references))])  # one unmeasured warmup
        for run in range(args.runs):
            for tag, expected in references.items():
                row = decode(r, audio[tag])
                ref = normalize(expected)
                row.update(model=name, snapshot=directory.name, run=run, fixture=tag,
                    reference=expected, edit_distance=distance(ref, normalize(row['text'])),
                    reference_chars=len(ref), audio_s=len(audio[tag])/48000)
                row['rtf'] = row['compute_ms']/1000/row['audio_s']
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
        del r
    summaries = {}
    for name in sorted({r['model'] for r in rows}):
        group = [r for r in rows if r['model'] == name]
        summaries[name] = {'runs': len(group),
            'empty': sum(not r['text'].strip() for r in group),
            'exact_matches': sum(r['edit_distance']==0 for r in group),
            'normalized_char_error_rate': sum(r['edit_distance'] for r in group)/sum(r['reference_chars'] for r in group),
            **{k+'_p50': statistics.median(r[k] for r in group) for k in ('rtf','tail_ms','chunk_p90_ms')},
            'tail_ms_p90': sorted(r['tail_ms'] for r in group)[min(len(group)-1, int(len(group)*.9))]}
    result = {'runtime': sherpa_onnx.__version__, 'runtime_module': sherpa_onnx.__file__,
        'synthetic_fixtures_only': True, 'wall_clock_paced': False, 'rows': rows, 'summary': summaries}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(summaries, indent=2), flush=True)


if __name__ == '__main__':
    main()
