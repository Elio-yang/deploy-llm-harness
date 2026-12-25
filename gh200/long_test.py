#!/usr/bin/python3
"""Two distinct synthetic code lookups with repeated context filler."""
from bench import call, gpu_check, proc, Monitor, MODEL
from concurrent.futures import ThreadPoolExecutor
import json, sys, time, threading, secrets

pid, count=map(int,sys.argv[1:])
assert 500<=count<=104750
gpu_check(pid)
slots=call('/slots')
assert len(slots)==2 and min(s['n_ctx'] for s in slots)>=count*10+1024
gate=threading.Barrier(2)
def request(label):
    key=label+'-'+secrets.token_hex(4).upper()
    text=(f'You are reviewing project {label}. The requested fixture identifier is {key}.\n'
          +' The quick brown fox jumps over the lazy dog.'*count+
          f'\nWhat is the fixture identifier for project {label} at the beginning of this request? Return only that exact identifier.')
    payload=dict(messages=[dict(role='user',content=text)],model=MODEL,seed=42,temperature=0,
                 max_tokens=512,cache_prompt=False,reasoning_effort='xhigh')
    gate.wait(timeout=15)
    start=time.monotonic()
    data=call('/v1/chat/completions',payload,timeout=1500)
    a=data['choices'][0]
    return dict(label=label,seconds=time.monotonic()-start,correct=a['message']['content'].strip()==key,
                finish=a['finish_reason'],usage=data['usage'],timings=data['timings'])
monitor=Monitor(pid)
monitor.start()
active=0
before=proc(pid)
start=time.monotonic()
try:
    with ThreadPoolExecutor(2) as pool:
        tasks=[pool.submit(request,t) for t in ['NORTH','SOUTH']]
        while not all(t.done() for t in tasks):
            if active<2: active=max(active,sum(s['is_processing'] for s in call('/slots')))
            time.sleep(.1)
        results=[task.result() for task in tasks]
finally:
    monitor.close()
after=proc(pid)
ok=active==2 and all(r['correct'] and r['finish']=='stop' for r in results)
print(json.dumps(dict(count=count,passed=ok,active=active,seconds=time.monotonic()-start,
                      results=results,peak_gpu_MiB=monitor.peak,peak_anon_MiB=monitor.anon,
                      before=before,after=after),indent=2))
sys.exit(0 if ok else 1)
