"""Compare SenseVoice and emotion2vec+ Base on a fixed balanced public subset.

Offline inference, no paid API or Discord. PyArrow is only a benchmark dependency.
Downloads two pinned test-split Parquet files if absent; preserves source IDs.
These are acted emotions and training-set overlap is unknown, not a blind eval.
"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from io import BytesIO
import json
from pathlib import Path
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))

import numpy as np
import pyarrow.parquet as pq
import soundfile as sf
import soxr
from huggingface_hub import hf_hub_download
from echotwin.providers.emotion import Emotion2vec, SenseVoiceEmotion, EMOTION2VEC_REVISION

SOURCES = [
    ('zh', 'zhan7721/cn-esd-5fold-0', 'af4fdfbc5a3b1eeaca29a36c18c3fb34f05b4023'),
    ('en', 'confit/cremad-parquet', '5a54051429170cc5b484cd7f715dfcb5fdf12195'),
]
EN_LABELS = ['ANGRY', 'DISGUSTED', 'FEARFUL', 'HAPPY', 'NEUTRAL', 'SAD']


def samples(per_class):
    out = []
    rng = random.Random(20260918)
    for lang, repo, revision in SOURCES:
        path = hf_hub_download(repo, 'data/test-00000-of-00001.parquet',
                               repo_type='dataset', revision=revision)
        rows = pq.read_table(path).to_pylist()
        rng.shuffle(rows)
        counts = Counter()
        for row in rows:
            label = EN_LABELS[row['label']] if lang == 'en' else row['label'].upper()
            if counts[label] >= per_class:
                continue
            counts[label] += 1
            audio, sr = sf.read(BytesIO(row['audio']['bytes']), dtype='float32')
            if audio.ndim > 1:
                audio = audio.mean(axis=1)
            if sr != 48000:
                audio = soxr.resample(audio, sr, 48000)
            pcm = (audio*32768).clip(-32768,32767).astype(np.int16).tobytes()
            out.append({'language':lang, 'source':repo, 'revision':revision,
                'id':row.get('file') or row['audio']['path'], 'expected':label,
                'duration_s':len(audio)/48000, 'pcm':pcm})
        print('Selected',lang,dict(counts),flush=True)
    rng.shuffle(out)
    return out


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--per-class', type=int, default=10)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.per_class <= 50:
        parser.error('--per-class must be 1..50')
    cases = samples(args.per_class)
    providers = {'sensevoice':SenseVoiceEmotion(), 'emotion2vec':Emotion2vec(min_confidence=.5)}
    warmup = {}
    for name, p in providers.items():
        start=time.perf_counter()
        await p.analyze(cases[0]['pcm'])
        warmup[name]=(time.perf_counter()-start)*1000
        print('Warmup',name,warmup[name],flush=True)
    rows=[]
    for i, case in enumerate(cases):
        for name in (list(providers) if i%2==0 else list(reversed(providers))):
            row={k:v for k,v in case.items() if k!='pcm'}
            row['candidate']=name
            start=time.perf_counter()
            try:
                result=await providers[name].analyze(case['pcm'])
                row.update(asdict(result) if result else {'error':'no_result'})
            except Exception as exc:
                row['error']=type(exc).__name__
            row['ms']=(time.perf_counter()-start)*1000
            rows.append(row)
            print(json.dumps(row,ensure_ascii=False),flush=True)
    summary={}
    for name in providers:
        for lang in ['zh','en','all']:
            group=[r for r in rows if r['candidate']==name and (lang=='all' or r['language']==lang)]
            times=sorted(r['ms'] for r in group)
            summary[name+'/'+lang]={'n':len(group),'errors':sum('error' in r for r in group),
                'correct':sum(r.get('emotion')==r['expected'] for r in group),
                'raw_correct':sum((r.get('raw_emotion') or r.get('emotion'))==r['expected'] for r in group),
                'p50_ms':statistics.median(times),'p90_ms':times[min(len(times)-1,int(len(times)*.9))],
                'confusion':dict(Counter(r['expected']+' -> '+r.get('emotion','ERROR') for r in group))}
    result={'seed':20260918,'per_class':args.per_class,'emotion2vec_revision':EMOTION2VEC_REVISION,
            'min_confidence':.5,'warmup_ms':warmup,'summary':summary,'rows':rows}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(summary,indent=2),flush=True)

if __name__=='__main__':
    asyncio.run(main())
