#!/usr/bin/python3
"""Bounded GH200 comparisons. Owns only the server process it launches."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import ctypes as c
import http.client, json, os, re, socket, subprocess, sys, threading, time, traceback
ROOT=Path(__file__).resolve().parent
MODEL='qwen4-v3-q8'
LOG=ROOT/'logs'
def call(path, payload=None, stream=False, timeout=180):
    conn=http.client.HTTPConnection('127.0.0.1',8080,timeout=timeout)
    conn.request('GET' if payload is None else 'POST',path,
                 None if payload is None else json.dumps(payload),{'Content-Type':'application/json'})
    res=conn.getresponse()
    if res.status!=200:
        raise RuntimeError(str(res.status)+' '+res.read(500).decode(errors='replace'))
    if stream: return res
    return json.load(res)

def ready():
    try: return call('/health',timeout=2)['status']=='ok'
    except (OSError, RuntimeError, http.client.HTTPException): return False

def gpu_check(pid):
    apps=subprocess.check_output(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader'],text=True).split()
    if apps!=[str(pid)] or not os.path.samefile(f'/proc/{pid}/exe',ROOT/'bin/llama-server'):
        raise RuntimeError('Expected only the GH200 trial on GPU 0')
    if any(s['is_processing'] for s in call('/slots')): raise RuntimeError('server busy')

def nfs():
    # Linux mount counters are optional. Local storage has no NFS traffic.
    for mount in Path('/proc/self/mountstats').read_text().split('device ')[1:]:
        if ' fstype nfs' not in mount or 'bytes:' not in mount:
            continue
        target = mount.split(' mounted on ', 1)[1].split(' with fstype ', 1)[0]
        if ROOT.is_relative_to(target):
            return int(mount.split('bytes:', 1)[1].split()[4])
    return 0

def proc(pid):
    prefix=Path('/proc')/str(pid)
    mem={k:int(v)//1024 for k,v in re.findall(r'(VmHWM|VmRSS|RssAnon|RssFile):\s+(\d+)',(prefix/'status').read_text())}
    st=(prefix/'stat').read_text().split()
    return dict(**mem,minor=int(st[9]),major=int(st[11]),cpu_s=(int(st[13])+int(st[14]))/os.sysconf('SC_CLK_TCK'),nfs=nfs())

class Monitor(threading.Thread):
    def __init__(self,pid):
        super().__init__(daemon=True)
        self.pid=pid
        self.done=threading.Event()
        self.peak=0
        self.anon=0
        self.mem=(c.c_ulonglong*3)()
        self.lib=c.CDLL('libnvidia-ml.so.1')
        self.dev=c.c_void_p()
        assert self.lib.nvmlInit_v2()==0 and self.lib.nvmlDeviceGetHandleByIndex_v2(0,c.byref(self.dev))==0
    def run(self):
        while not self.done.is_set():
            if self.lib.nvmlDeviceGetMemoryInfo(self.dev,self.mem)==0:
                self.peak=max(self.peak,self.mem[2]//1048576)
            try:
                m=re.search(r'RssAnon:\s+(\d+)',Path(f'/proc/{self.pid}/status').read_text())
                if m: self.anon=max(self.anon,int(m[1])//1024)
            except OSError: return
            self.done.wait(.05)
    def close(self):
        self.done.set()
        self.join()
        self.lib.nvmlShutdown()

def one(tag,gate,repeats,effort):
    expected=' '.join(f'{tag}{i}' for i in range(1,25))
    filler=' The quick brown fox jumps over the lazy dog.' * repeats
    prompt=f'Batch {tag}. Ignore the filler text between brackets. [{filler}]\nReply with exactly this text, without quotes or punctuation: '+expected
    data=dict(model=MODEL,messages=[dict(role='user',content=prompt)],temperature=0,seed=42,
              stream=True,max_tokens=512 if effort=='xhigh' else 96,cache_prompt=False,reasoning_effort=effort)
    gate.wait(timeout=10)
    start=time.monotonic()
    res=call('/v1/chat/completions',data,True)
    ttft=visible=finish=None
    out=''
    timings={}
    for line in res:
        if not line.startswith(b'data: '): continue
        if line.strip()==b'data: [DONE]': break
        event=json.loads(line[6:])
        if 'error' in event: raise RuntimeError(event['error'])
        timings.update(event.get('timings',{}))
        for ch in event.get('choices',[]):
            delta=ch.get('delta',{})
            s=delta.get('content') or ''
            elapsed=time.monotonic()-start
            if s or delta.get('reasoning_content') or delta.get('reasoning'):
                if ttft is None: ttft=elapsed
            if s and visible is None: visible=elapsed
            out+=s
            finish=ch.get('finish_reason') or finish
    return dict(tag=tag,correct=out.strip()==expected and finish=='stop',reason=finish,ttft=ttft,
                first_visible=visible,seconds=time.monotonic()-start,timings=timings)

def group(pid,n=1,repeats=48,effort='off'):
    gpu_check(pid)
    before=proc(pid)
    gate=threading.Barrier(n)
    active=0
    with ThreadPoolExecutor(n) as pool:
        start=time.monotonic()
        tasks=[pool.submit(one,k,gate,repeats,effort) for k in 'AB'[:n]]
        while not all(t.done() for t in tasks):
            if active<n: active=max(active,sum(s['is_processing'] for s in call('/slots')))
            time.sleep(.025)
        results=[t.result() for t in tasks]
    end=proc(pid)
    for k in ['minor','major','cpu_s','nfs']: end[k]-=before[k]
    return dict(active=active,n=n,repeats=repeats,effort=effort,results=results,proc=end,
                wall_s=time.monotonic()-start,passed=active==n and all(t['correct'] for t in results))

def run(label,args,existing=None,extra=False):
    assert re.fullmatch('[a-zA-Z0-9_-]+',label)
    def write(**values):
        with (LOG/(label+'.jsonl')).open('a') as f:
            print(json.dumps(values),file=f)
        print(label,values,flush=True)
    if (LOG/(label+'.jsonl')).exists(): raise ValueError('Use a fresh label')
    p=None
    if existing:
        pid=existing
        start=float((LOG/'cold.start').read_text())
        baseline=int((LOG/'cold.nfs').read_text().split('bytes:')[1].split()[4])
    else:
        start=time.time()
        baseline=nfs()
        with (LOG/(label+'.log')).open('x') as f:
            p=subprocess.Popen(['./serve.sh','--benchmark',*args],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
        pid=p.pid
    monitor=Monitor(pid)
    monitor.start()
    try:
        while not ready():
            if p and p.poll() is not None: raise RuntimeError('process exited '+str(p.returncode))
            if time.time()-start>1200: raise TimeoutError('load')
            time.sleep(.075)
        elapsed=time.time()-start
        gpu_check(pid)
        info=call('/props')
        slots=call('/slots')
        cap=[s['n_ctx'] for s in slots]
        write(args=args,pid=pid,load_s=elapsed,nfs_bytes=nfs()-baseline,at_load=proc(pid),
              model=info['model_alias'],slots=cap,gpu_MiB=monitor.peak)
        assert cap==[int(args[1])]*int(args[2]) and info['model_alias']==MODEL
        for n in [1,1]+([2,2] if len(slots)==2 else []):
            write(**group(pid,n))
        if extra:
            write(**group(pid,len(slots),48,'xhigh'))
            write(**group(pid,len(slots),820,'off'))
    except Exception as e:
        write(error=str(e))
        raise
    finally:
        monitor.close()
        write(peak_gpu_MiB=monitor.peak,peak_anon_MiB=monitor.anon,final=proc(pid) if Path(f'/proc/{pid}/status').exists() else None)
        if p and p.poll() is None:
            p.terminate()
            p.wait(timeout=40)
            time.sleep(2)

if __name__=='__main__':
    assert os.uname().machine=='aarch64'
    os.umask(0o077)
    LOG.mkdir(mode=0o700, exist_ok=True)
    if sys.argv[1]=='cold':
        run('cold',['lazy','32768','1'],int(sys.argv[2]))
    else:
        for recipe in sys.argv[1:]:
            label,*args=recipe.split(':')
            extra=args[-1]=='extra'
            if extra: args.pop()
            run(label,args,extra=extra)
