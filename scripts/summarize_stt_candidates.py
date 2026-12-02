"""Aggregate paired candidate runs without treating repeats as new samples."""
from __future__ import annotations
import json
import statistics
from pathlib import Path
import numpy as np
from bench_stt_candidates import DATA


def main():
    summaries={};all_rows={}
    for path in sorted(DATA.glob('*.jsonl')):
        if '-smoke' in path.stem or '-paced' in path.stem:continue
        records=[json.loads(line) for line in path.read_text().splitlines()]
        metadata=records[0];rows=records[1:];all_rows[path.stem]=rows
        summary={'metadata':metadata,'samples':len(rows),'errors':sum('error' in r for r in rows),'groups':{}}
        for group in ['zh','en','mixed','synthetic','non-speech']:
            group_rows=[r for r in rows if r['group']==group]
            valid=[r for r in group_rows if 'error' not in r]
            # An unknown reference span has no reliable target. Keep the raw
            # metric in JSONL, but exclude the same marked clip from every
            # primary mixed score. No model-dependent sample filtering.
            scored=[r for r in valid if '[UNK]' not in r['reference']]
            units=sum(r['reference_units'] for r in scored)
            item={'samples':len(group_rows),'scored':len(scored),
                  'excluded_unknown_reference':sum('[UNK]' in r['reference'] for r in group_rows)}
            if valid:
                item.update(compute_p50_ms=statistics.median(r['compute_ms'] for r in valid),
                            compute_p90_ms=float(np.percentile([r['compute_ms'] for r in valid],90)),
                            rtf_p50=statistics.median(r['rtf'] for r in valid),
                            nonempty=sum(bool(r['text'].strip()) for r in valid))
            if units:
                item.update(metric=scored[0]['metric'],error_percent=100*sum(r['edits'] for r in scored)/units,
                            reference_units=units,edits=sum(r['edits'] for r in scored))
            summary['groups'][group]=item
        real=[r for r in rows if r['group'] in ['zh','en','mixed'] and 'error' not in r]
        if real:
            summary['real_compute_p50_ms']=statistics.median(r['compute_ms'] for r in real)
            summary['peak_rss_mb']=max(r['peak_rss_mb'] for r in rows if 'peak_rss_mb' in r)
        paced=DATA/f'{path.stem}-paced.jsonl'
        if paced.exists():
            pr=[json.loads(line) for line in paced.read_text().splitlines()]
            summary['paced']={'samples':len(pr),'after_file_end_p50_ms':statistics.median(r['after_file_end_ms'] for r in pr),
                              'after_file_end_p90_ms':float(np.percentile([r['after_file_end_ms'] for r in pr],90))}
        summaries[path.stem]=summary
    # Paired clip bootstrap for the current bilingual baseline versus Qwen.
    # Clips, not speakers, are the resampling unit; this is not a population CI.
    paired={}
    for candidate in ['qwen-0.6b','qwen-1.7b','funasr-nano','firered']:
        if candidate not in all_rows or 'zipformer-2023' not in all_rows:continue
        other={r['id']:r for r in all_rows[candidate] if 'error' not in r}
        paired[candidate]={}
        for group in ['zh','en','mixed']:
            base=[r for r in all_rows['zipformer-2023'] if r['group']==group and r['id'] in other and '[UNK]' not in r['reference'] and 'error' not in r]
            if not base:continue
            a=np.array([r['edits'] for r in base]);b=np.array([other[r['id']]['edits'] for r in base]);n=np.array([r['reference_units'] for r in base])
            indices=np.random.default_rng(20260918).integers(0,len(base),(2000,len(base)))
            delta=100*((b-a)[indices].sum(axis=1)/n[indices].sum(axis=1))
            paired[candidate][group]={'candidate_minus_baseline_pp':100*(b-a).sum()/n.sum(),
                                     'clip_bootstrap_95_percentile':np.percentile(delta,[2.5,97.5]).tolist()}
    paced_results={}
    for path in sorted(DATA.glob('*-paced.jsonl')):
        rows=[json.loads(line) for line in path.read_text().splitlines()]
        if not rows:continue
        first=[r['first_partial_ms'] for r in rows if r['first_partial_ms'] is not None]
        paced_results[path.stem]={
            'samples':len(rows),
            'after_file_end_p50_ms':statistics.median(r['after_file_end_ms'] for r in rows),
            'after_file_end_p90_ms':float(np.percentile([r['after_file_end_ms'] for r in rows],90)),
            'first_partial_p50_ms':statistics.median(first) if first else None,
            'nonempty_partial_count':len(first),
            'empty_speech_finals':sum(not r['text'].strip() for r in rows if r['reference']),
            'groups':{g:{'edits':sum(r['edits'] for r in rows if r['group']==g),
                         'reference_units':sum(r['reference_units'] for r in rows if r['group']==g)}
                      for g in ['zh','en','mixed','synthetic']}}
    result={'models':summaries,'paired_clip_bootstrap':paired,'paced_results':paced_results}
    (DATA/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    for name,s in summaries.items():
        print(name,s['samples'],s['errors'],{g:round(s['groups'][g].get('error_percent',0),2) for g in ['zh','en','mixed']},round(s.get('real_compute_p50_ms',0)), 'ms')


if __name__=='__main__':main()
