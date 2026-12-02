"""Paced local streaming test: model receives each 100 ms only as time elapses.

Measures first partial and final output relative to file end. No VAD endpoint
wait, Discord transport, or LLM is included. Run models sequentially.
"""
from __future__ import annotations
import argparse
import json
import time
from pathlib import Path
import numpy as np
import soundfile as sf
from bench_stt_candidates import DATA, REPOS, score


def factory(name):
    if name.startswith('qwen-'):
        from mlx_qwen3_asr import Session as QwenSession
        import mlx.core as mx
        path=json.loads((DATA/'models.json').read_text())[REPOS['qwen-0.6b']]['path']
        model=QwenSession(path)
        mode='latency' if name.endswith('latency') else 'accuracy'
        class Session:
            def __init__(self):
                self.s=model.init_streaming(chunk_size_sec=2.0 if '-2s-' in name else 0.5,finalization_mode=mode,max_new_tokens=128)
            def feed(self,pcm):
                self.s=model.feed_audio(pcm,self.s);mx.synchronize();return self.s.text
            def finish(self):
                self.s=model.finish_streaming(self.s);mx.synchronize();return self.s.text
        return Session
    if name == 'nemotron':
        import mlx.core as mx
        from mlx_audio.stt import load
        path = json.loads((DATA/'models.json').read_text())[REPOS[name]]['path']
        model = load(path);mx.eval(model.parameters())
        model.default_att_context_size = [56,3]
        class Session:
            def __init__(self):
                self.s = model.create_streaming_session(language='auto');self.text=''
            def feed(self, pcm):
                self.s.feed(pcm)
                # Inspected mlx-audio 0.5.4 internals: an empty step result is
                # not a completion signal. Drain queued PCM and encoded frames.
                while self.s._queued or self.s._encoded:
                    self.text += ''.join(self.s.step(max_decode_tokens=128))
                mx.synchronize()
                return self.text
            def finish(self):
                self.s.close()
                while not self.s.done:
                    self.text += ''.join(self.s.step(max_decode_tokens=128))
                mx.synchronize()
                return self.text
        return Session
    if name.startswith('moonshine'):
        from moonshine_voice import Transcriber, ModelArch
        lang = 'zh' if name.endswith('zh') else 'en'
        info=json.loads((DATA/'moonshine.json').read_text())[lang]
        model=Transcriber(info['path'],ModelArch(info['arch']),
                          options={'max_tokens_per_second':13.0,'vad_threshold':0})
        class Session:
            def __init__(self):
                # Explicit 500 ms updates avoid hidden duplicate inference.
                self.s=model.create_stream(update_interval=9999);self.s.start()
                self.samples=0;self.last=0;self.text=''
            def feed(self, pcm):
                self.s.add_audio(pcm.tolist(),16000);self.samples+=len(pcm)
                if self.samples-self.last>=8000:
                    self.text=' '.join(l.text for l in self.s.update_transcription().lines)
                    self.last=self.samples
                return self.text
            def finish(self):
                result=self.s.stop()
                text=' '.join(l.text for l in result.lines)
                self.s.close();return text
        return Session
    if name=='zipformer-2023':
        import sherpa_onnx
        from huggingface_hub import snapshot_download
        files=['encoder-epoch-99-avg-1.int8.onnx','decoder-epoch-99-avg-1.onnx','joiner-epoch-99-avg-1.int8.onnx']
        p=Path(snapshot_download('csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20',local_files_only=True,allow_patterns=[*files,'tokens.txt']))
        model=sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(p/'tokens.txt'),
            encoder=str(p/files[0]),decoder=str(p/files[1]),joiner=str(p/files[2]),num_threads=2,sample_rate=16000,feature_dim=80)
        class Session:
            def __init__(self): self.s=model.create_stream()
            def feed(self,pcm):
                self.s.accept_waveform(16000,pcm)
                while model.is_ready(self.s):model.decode_stream(self.s)
                return model.get_result(self.s)
            def finish(self):
                self.s.accept_waveform(16000,np.zeros(6400,dtype=np.float32));self.s.input_finished()
                while model.is_ready(self.s):model.decode_stream(self.s)
                return model.get_result(self.s)
        return Session
    raise ValueError(name)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True,choices=['nemotron','moonshine-zh','moonshine-en','zipformer-2023','qwen-0.6b-latency','qwen-0.6b-accuracy','qwen-0.6b-2s-latency','qwen-0.6b-2s-accuracy'])
    args=p.parse_args()
    all_items=json.loads((DATA/'manifest.json').read_text())
    chosen=[]
    for group in ['zh','en','mixed']:
        chosen += sorted([i for i in all_items if i['group']==group], key=lambda i:i['audio_s'])[:2]
    chosen += [i for i in all_items if i['id'] in ['synthetic-short','synthetic-wake_query','synthetic-code_switch','silence']]
    make=factory(args.model)
    # Warm without pacing, outside recorded samples.
    pcm,_=sf.read(chosen[0]['path'],dtype='float32');s=make()
    for i in range(0,len(pcm),1600):s.feed(pcm[i:i+1600])
    s.finish()
    with (DATA/f'{args.model}-paced.jsonl').open('w') as f:
        for item in chosen:
            pcm,_=sf.read(item['path'],dtype='float32');s=make();first=None;updates=[]
            start=time.perf_counter();last='';compute=0
            for i in range(0,len(pcm),1600):
                chunk=pcm[i:i+1600]
                deadline=start+(i+len(chunk))/16000
                time.sleep(max(0,deadline-time.perf_counter()))
                t=time.perf_counter();text=s.feed(chunk);compute+=time.perf_counter()-t
                if text and first is None:first=(time.perf_counter()-start)*1000
                if text!=last:
                    updates.append({'at_ms':(time.perf_counter()-start)*1000,'text':text});last=text
            t=time.perf_counter();text=s.finish();final=time.perf_counter();compute+=final-t
            row={**item,'model':args.model,'text':text,'first_partial_ms':first,
                'after_file_end_ms':(final-start-len(pcm)/16000)*1000,
                'finish_compute_ms':(final-t)*1000,'total_compute_ms':compute*1000,
                'updates':updates,**score(item['reference'],text,item['group'])}
            f.write(json.dumps(row,ensure_ascii=False)+'\n');f.flush()
            print(json.dumps({k:row[k] for k in ['id','text','first_partial_ms','after_file_end_ms']},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
