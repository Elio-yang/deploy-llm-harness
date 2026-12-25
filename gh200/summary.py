#!/usr/bin/python3
"""Show per-run and per-wave results, without logging any prompts."""
import json, sys, statistics
from pathlib import Path
paths=sorted((Path(__file__).resolve().parent/'logs').glob('*.jsonl'),key=lambda p:p.stat().st_mtime)
print('name        load  gpuMiB rssMiB anonMiB   N  effort  prompt    TTFTms   PP/s    TG/s  output  visible_ms    faults  NFS_MiB  pass')
for path in paths:
    if sys.argv[1:] and path.stem not in sys.argv:continue
    rows=[json.loads(s) for s in path.read_text().splitlines()]
    if not rows: continue
    h=rows[0]
    end=rows[-1]
    errors=[r['error'] for r in rows if 'error' in r]
    for err in errors:print(path.stem,'error',err)
    for row in rows:
        if 'results' not in row:continue
        r=row['results']
        def avg(k,sub=None):
            return statistics.mean((x[sub] if sub else x).get(k) or 0 for x in r)
        def t(k):return avg(k,'timings')
        print(f"{path.stem:12s}{h['load_s']:5.1f}{end.get('peak_gpu_MiB',0):8}{(end.get('final') or {}).get('VmHWM',0):7}{end.get('peak_anon_MiB',0):8}{row['active']:4}{row['effort']:>8}{t('prompt_n'):7.0f}{avg('ttft')*1000:11.1f}{t('prompt_per_second'):8.0f}{t('predicted_per_second'):8.1f}{t('predicted_n'):8.1f}{avg('first_visible')*1000:12.1f}{row['proc']['major']:10}{row['proc']['nfs']/2**20:9.1f}   {row['passed']}")
