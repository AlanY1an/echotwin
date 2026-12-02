"""Isolated local ASR comparison. No bot configuration changes or API calls.

Prepare: --prepare (requires downloaded FLEURS/ASCEND paths in data directory).
Run one model per process: --model NAME. Models are loaded before timed inference.
Whole-utterance timing is compute, NOT streaming response or endpoint latency.
"""
from __future__ import annotations
import argparse
import io
import json
import random
import re
import resource
import time
import unicodedata
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data/benchmarks/stt-review'
REPOS = {
    'qwen-0.6b': 'mlx-community/Qwen3-ASR-0.6B-8bit',
    'qwen-1.7b': 'mlx-community/Qwen3-ASR-1.7B-8bit',
    'nemotron': 'mlx-community/nemotron-3.5-asr-streaming-0.6b-8bit',
    'firered': 'mlx-community/FireRedASR2-AED-mlx',
    'funasr-nano': 'mlx-community/Fun-ASR-Nano-2512',
    'whisper-turbo': 'mlx-community/whisper-large-v3-turbo',
}


def prepare():
    import pyarrow.parquet as pq
    from scipy.signal import resample_poly
    from math import gcd
    manifest = []
    audio_dir = DATA/'audio'
    audio_dir.mkdir(parents=True, exist_ok=True)
    paths = json.loads((DATA/'datasets.json').read_text())
    sources = [('zh', paths['cmn_hans_cn']), ('en', paths['en_us']),
               ('mixed', (DATA/'ascend-path.txt').read_text().strip())]
    for lang, path in sources:
        table = pq.read_table(path)
        cols = [c for c in table.column_names if c != 'audio']
        meta = table.select(cols).to_pylist()
        candidates = []
        for i, row in enumerate(meta):
            ref = row.get('raw_transcription') or row.get('transcription')
            if not ref:
                continue
            if lang == 'mixed' and not (re.search('[\u4e00-\u9fff]', ref) and re.search('[a-zA-Z]', ref)):
                continue
            if 'num_samples' in row and not 2 <= row['num_samples']/16000 <= 18:
                continue
            candidates.append(i)
        random.Random(20260918).shuffle(candidates)
        for index in candidates:
            row = table.slice(index, 1).to_pylist()[0]
            pcm, sr = sf.read(io.BytesIO(row['audio']['bytes']), dtype='float32')
            if pcm.ndim > 1:
                pcm = pcm.mean(axis=1)
            if not 2 <= len(pcm)/sr <= 18:
                continue
            if sr != 16000:
                g = gcd(sr, 16000)
                pcm = resample_poly(pcm, 16000//g, sr//g).astype(np.float32)
            item_id = f'{lang}-{index:04d}'
            output = audio_dir/f'{item_id}.wav'
            sf.write(output, pcm, 16000, subtype='PCM_16')
            manifest.append({'id': item_id, 'group': lang, 'path': str(output),
                'reference': row.get('raw_transcription') or row['transcription'],
                'source': 'CAiRE/ASCEND' if lang == 'mixed' else 'google/fleurs',
                'revision': '737e9800ae31be9932ba8464c80366559bd28424' if lang == 'mixed' else '70bb2e84b976b7e960aa89f1c648e09c59f894dd',
                'row': index, 'audio_s': len(pcm)/16000})
            if sum(x['group'] == lang for x in manifest) == 30:
                break
    refs = {'short':'你好', 'medium':'现在几点了', 'long':'今天天气怎么样我想出门跑步顺便买点东西',
            'wake_only':'一点点点', 'wake_query':'一点点点现在几点', 'code_switch':'hello现在几点了',
            'quiet':'现在几点了', 'noisy':'现在几点了'}
    for tag, ref in refs.items():
        pcm, sr = sf.read(ROOT/'tests/harness/fixtures'/f'{tag}.wav', dtype='float32')
        pcm = resample_poly(pcm, 1, 3).astype(np.float32)
        output = audio_dir/f'synthetic-{tag}.wav'
        sf.write(output, pcm, 16000, subtype='PCM_16')
        manifest.append({'id':f'synthetic-{tag}', 'group':'synthetic', 'path':str(output),
                         'reference':ref, 'audio_s':len(pcm)/16000})
    for tag, pcm in [('silence', np.zeros(48000)), ('noise', np.random.default_rng(20260918).normal(0,.01,48000))]:
        output = audio_dir/f'{tag}.wav'; sf.write(output, pcm, 16000, subtype='PCM_16')
        manifest.append({'id':tag, 'group':'non-speech', 'path':str(output), 'reference':'', 'audio_s':3})
    random.Random(20260918).shuffle(manifest)
    (DATA/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
    print('Prepared', len(manifest), 'samples', {g:sum(x['group']==g for x in manifest) for g in ['zh','en','mixed','synthetic','non-speech']})


def score(reference, hypothesis, group):
    from opencc import OpenCC
    from rapidfuzz.distance import Levenshtein
    from transformers.models.whisper.english_normalizer import EnglishTextNormalizer
    if group == 'en':
        normalize = EnglishTextNormalizer({})
        ref, hyp = normalize(reference).split(), normalize(hypothesis).split()
        metric = 'WER'
    else:
        converter = OpenCC('t2s')
        def tokens(s):
            s = converter.convert(unicodedata.normalize('NFKC', s).lower())
            if group == 'zh':
                return [c for c in s if c.isalnum()]
            return re.findall(r"[\u3400-\u9fff]|[a-z0-9]+(?:'[a-z]+)?", s)
        ref, hyp = tokens(reference), tokens(hypothesis)
        metric = 'CER' if group == 'zh' else 'MER'
    return {'metric':metric, 'edits':Levenshtein.distance(ref,hyp), 'reference_units':len(ref),
            'hypothesis_units':len(hyp)}


def make_decoder(name):
    if name.startswith('zipformer'):
        import sherpa_onnx
        from huggingface_hub import snapshot_download
        if name == 'zipformer-2025':
            repo = 'csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30'
            files = ['encoder.int8.onnx','decoder.onnx','joiner.int8.onnx']
        else:
            repo = 'csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20'
            files = ['encoder-epoch-99-avg-1.int8.onnx','decoder-epoch-99-avg-1.onnx','joiner-epoch-99-avg-1.int8.onnx']
        d = Path(snapshot_download(repo, local_files_only=True, allow_patterns=[*files,'tokens.txt']))
        model = sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(d/'tokens.txt'),
            encoder=str(d/files[0]), decoder=str(d/files[1]), joiner=str(d/files[2]),
            num_threads=2, sample_rate=16000, feature_dim=80)
        def decode(pcm, item):
            stream = model.create_stream()
            for start in range(0,len(pcm),1600):
                stream.accept_waveform(16000,pcm[start:start+1600])
                while model.is_ready(stream): model.decode_stream(stream)
            stream.accept_waveform(16000,np.zeros(6400,dtype=np.float32));stream.input_finished()
            while model.is_ready(stream): model.decode_stream(stream)
            return model.get_result(stream)
        return decode, {'repo':repo,'revision':d.name,'mode':'unpaced 100ms streaming blocks','threads':2}
    if name.startswith('moonshine'):
        from moonshine_voice import Transcriber, ModelArch
        info = json.loads((DATA/'moonshine.json').read_text())
        lang = 'zh' if name == 'moonshine-zh' else 'en'
        model = Transcriber(info[lang]['path'], ModelArch(info[lang]['arch']),
            options={'max_tokens_per_second':13.0,'vad_threshold':0})
        def decode(pcm,item):
            return ' '.join(l.text for l in model.transcribe_without_streaming(pcm.tolist(),16000).lines)
        return decode, {'model':info[lang],'mode':'whole utterance, VAD disabled','language':lang}
    if name == 'sensevoice':
        from funasr import AutoModel
        model = AutoModel(model=str(ROOT/'models/SenseVoiceSmall'), device='cpu', disable_update=True,
                          disable_pbar=True, disable_log=True)
        def decode(pcm,item):
            r = model.generate(input=pcm, cache={}, language='auto', use_itn=True, disable_pbar=True)
            return re.sub(r'<\|.*?\|>','',r[0]['text']).strip()
        return decode, {'repo':'iic/SenseVoiceSmall','device':'cpu','mode':'whole utterance'}
    import mlx.core as mx
    repo = REPOS[name]
    paths = json.loads((DATA/'models.json').read_text())
    d = (DATA/'funasr-path.txt').read_text().strip() if name == 'funasr-nano' else paths[repo]['path']
    if name == 'whisper-turbo':
        import mlx_whisper
        def decode(pcm,item):
            return mlx_whisper.transcribe(pcm, path_or_hf_repo=d, temperature=0,
                condition_on_previous_text=False, verbose=None)['text']
    else:
        from mlx_audio.stt import load
        model = load(d)
        mx.eval(model.parameters())
        def decode(pcm,item):
            kwargs = {'max_tokens':256,'temperature':0,'verbose':False}
            if name == 'firered': kwargs = {'beam_size':3,'max_len':256}
            elif name == 'nemotron': kwargs = {'language':'auto','att_context_size':[56,3]}
            r = model.generate(mx.array(pcm), **kwargs)
            mx.synchronize()
            return r.text
    return decode, {'repo':repo,'revision':Path(d).name,'mode':'whole utterance',
                    'settings':'auto language; Nemotron context [56,3]; FireRed beam 3; AR max_tokens 256'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prepare',action='store_true')
    p.add_argument('--model',choices=[*REPOS,'zipformer-2023','zipformer-2025','moonshine-zh','moonshine-en','sensevoice'])
    p.add_argument('--limit',type=int,default=0)
    args = p.parse_args()
    if args.prepare: prepare();return
    if not args.model: p.error('--model is required')
    manifest = json.loads((DATA/'manifest.json').read_text())
    if args.limit: manifest = manifest[:args.limit]
    # Load all PCM before timing; one model per process, no concurrent inference.
    audio = {r['id']:sf.read(r['path'],dtype='float32')[0] for r in manifest}
    t = time.perf_counter();decode, metadata = make_decoder(args.model)
    load_s = time.perf_counter()-t
    warm = manifest[0]; t=time.perf_counter(); decode(audio[warm['id']],warm)
    first_s = time.perf_counter()-t
    result_path = DATA/f'{args.model}{"-smoke" if args.limit else ""}.jsonl'
    with result_path.open('w') as f:
        f.write(json.dumps({'type':'metadata','model':args.model,'load_s':load_s,'first_inference_s':first_s,**metadata})+'\n');f.flush()
        for item in manifest:
            t=time.perf_counter()
            try:
                text = decode(audio[item['id']],item)
                elapsed=time.perf_counter()-t
                row={**item,'model':args.model,'text':text,'compute_ms':elapsed*1000,
                    'rtf':elapsed/item['audio_s'],**score(item['reference'],text,item['group'])}
            except Exception as exc:
                row={**item,'model':args.model,'error':repr(exc)}
            row['peak_rss_mb']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024**2
            f.write(json.dumps(row,ensure_ascii=False)+'\n');f.flush()
            print(json.dumps({k:row.get(k) for k in ['id','text','compute_ms','error']},ensure_ascii=False),flush=True)


if __name__ == '__main__': main()
