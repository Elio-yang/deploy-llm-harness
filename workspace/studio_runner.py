"""Single-GPU private previews. Only the fixed GH200 model drivers may run."""
import base64
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import pwd
import secrets
import signal
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
BINDING = HERE / 'deployment.json'
if BINDING.is_file():
    config = json.loads(BINDING.read_text())
elif HERE.name == 'workspace':
    # Direct, owner-initiated probes from the source checkout.
    config = dict(gh=str(HERE.parent / 'gh200'), uid=os.getuid(),
                  host=os.uname().nodename, tmux_tmpdir=os.getenv('TMUX_TMPDIR'))
else:
    raise RuntimeError('Missing deployment binding. Reinstall the workspace helper.')
GH = Path(config['gh'])
RUNTIME = GH / 'multimodel-runtime'
IMAGE_ENGINES = ('image', 'moss')
ENGINES = ('mistral', *IMAGE_ENGINES)
IMAGE_OPTIONS = json.loads((Path(__file__).resolve().parent/'web/image-options.json').read_text())
USER_ID = config['uid']
ACCOUNT = pwd.getpwuid(os.getuid())
ENV = {'HOME': ACCOUNT.pw_dir, 'USER': ACCOUNT.pw_name, 'PATH':'/usr/bin:/bin',
       'LANG':'C.UTF-8', 'CUDA_VISIBLE_DEVICES':'0', 'XDG_RUNTIME_DIR':f'/run/user/{USER_ID}'}
TIME_LIMIT = 1800


class Unavailable(Exception):
    """Static notices intended for the owner. Never include model output or paths."""


def _trusted(path, directory=False):
    st = path.lstat()
    return (st.st_uid == USER_ID and not st.st_mode & 0o022 and
            (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)))


def _check(model, probe=False):
    if (model not in ENGINES or os.getuid() != USER_ID or
            USER_ID == 0 or os.uname().nodename != config['host'] or os.uname().machine != 'aarch64'):
        raise Unavailable('Private previews require the GH200 workspace connection.')
    try:
        for folder in (GH, RUNTIME, GH/'models-private'):
            if not _trusted(folder, True) or folder.stat().st_mode & 0o077:
                raise Unavailable('Private runtime permissions need verification.')
        # MOSS uses its own native CUDA entry point. Keep the original digest
        # ordering unchanged for the two Python environments.
        if model == 'moss':
            parts = ('moss.sh','moss.py','protocol.py','moss-native.cpp','moss-native.sha256')
        else:
            parts = ('run-private.sh','protocol.py',model+'.sh',model+'.py')
        files = (GH/'trial.sh', GH/'serve.sh', *(RUNTIME/name for name in parts), RUNTIME/'.local-root')
        if any(not _trusted(p) for p in files):
            raise Unavailable('Private runtime permissions need verification.')
        local = files[-1].read_text().strip()
        if (not re.fullmatch(r'/tmp/gh200-llm\.[a-zA-Z0-9]+', local)
                or not _trusted(Path(local), True) or Path(local).stat().st_mode & 0o077):
            raise Unavailable('The private runtime needs to be restored on GH200.')
        bin_dir = Path(local)/model/'bin'
        if model == 'moss':
            executable = bin_dir/'moss-native'
            if (not _trusted(bin_dir.parent, True) or not _trusted(bin_dir, True)
                    or not _trusted(executable) or stat.S_IMODE(executable.stat().st_mode)!=0o700):
                raise Unavailable('The private MOSS executable needs verification.')
        elif not (bin_dir/'python').is_file():
            raise Unavailable('The private runtime needs to be restored on GH200.')
        h = hashlib.sha256()
        for p in files:
            h.update(hashlib.sha256(p.read_bytes()).digest())
        stamp = RUNTIME / ('.verified-' + model)
        if not probe and (not _trusted(stamp) or stamp.read_text().strip() != h.hexdigest()):
            raise Unavailable('Waiting for a verified GPU test.')
        return stamp, h.hexdigest()
    except OSError:
        raise Unavailable('Waiting for installation and a verified GPU test.') from None


def status():
    models = {}
    for name in ENGINES:
        try:
            _check(name)
        except Unavailable as e:
            models[name] = {'ready':False, 'detail':str(e)}
        else:
            models[name] = {'ready':True, 'detail':'Private preview · exclusive GPU'}
    return models


def _control(action):
    # trial.sh verifies the exact account, pane, executable, listener and both idle slots.
    control_env = ENV.copy()
    if config['tmux_tmpdir']:
        control_env['TMUX_TMPDIR'] = config['tmux_tmpdir']
    return subprocess.run([str(GH/'trial.sh'),action], cwd=GH, env=control_env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=45).returncode == 0


def _free():
    result = subprocess.run(['/usr/bin/nvidia-smi','--query-gpu=memory.free',
                             '--format=csv,noheader,nounits'], env=ENV,
                            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,timeout=8)
    return result.returncode == 0 and result.stdout.strip().isdigit() and int(result.stdout.strip()) > 97000


def _healthy():
    c = http.client.HTTPConnection('127.0.0.1',8080,timeout=3)
    try:
        c.request('GET','/health')
        r=c.getresponse()
        return r.status==200 and json.loads(r.read(4096)).get('status')=='ok'
    except (OSError, ValueError, http.client.HTTPException, AttributeError):
        return False
    finally:
        c.close()


def _wait_for(check, seconds):
    deadline = time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            if check():
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    return False


def _terminate(child):
    if child.poll() is not None:
        return
    try:
        os.killpg(child.pid,signal.SIGTERM)
        child.wait(timeout=6)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid,signal.SIGKILL)
        child.wait(timeout=10)
    except ProcessLookupError:
        pass


def _request(payload):
    ident = secrets.token_hex(12)
    if payload['model'] in IMAGE_ENGINES:
        opts = IMAGE_OPTIONS['moss'] if payload['model']=='moss' else IMAGE_OPTIONS
        width,height = opts['aspects'][payload.get('aspect','1:1')]
        steps = payload.get('steps',opts['defaultSteps'])
        seed = payload['seed'] if 'seed' in payload else secrets.randbelow(opts['maxSeed'] + 1)
        if (type(steps) is not int or not opts['minSteps'] <= steps <= opts['maxSteps']
                or type(seed) is not int or not 0 <= seed <= opts['maxSeed']
                or width % 32 or height % 32 or width * height > 1536 * 1024):
            raise Unavailable('Unsupported image parameters.')
        return dict(id=ident,prompt=payload['prompt'],width=width,height=height,steps=steps,seed=seed)
    if payload['model']=='mistral':
        return dict(id=ident,messages=payload['messages'],effort=payload['effort'],temperature=0.7,max_tokens=4096)
    raise Unavailable('Unknown preview.')


def _invoke(payload, cancelled):
    request = _request(payload)
    driver = RUNTIME/(payload['model']+'.sh')
    child = subprocess.Popen([str(driver)],cwd=RUNTIME,env=ENV,start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    body = (json.dumps(request,ensure_ascii=False)+'\n').encode()
    deadline = time.monotonic()+TIME_LIMIT
    try:
        while True:
            if cancelled():
                raise Unavailable('Private job cancelled.')
            if time.monotonic()>deadline:
                raise Unavailable('The model reached its time limit.')
            try:
                reply = child.communicate(body,timeout=.4)[0]
                break
            except subprocess.TimeoutExpired as e:
                body=None
                if e.output and len(e.output)>18*1024**2:
                    raise Unavailable('The result was too large.')
        if child.returncode or len(reply)>18*1024**2:
            raise Unavailable('The model failed to finish this request.')
        result = json.loads(reply)
        if (isinstance(result,dict) and result.get('id')==request['id']
                and result.get('error')=='prompt_too_long'):
            raise Unavailable('This prompt exceeds the image encoder’s token limit. Shorten the description and try again.')
        if not isinstance(result,dict) or result.get('id')!=request['id'] or 'error' in result:
            raise Unavailable('The model did not return a usable result.')
        if payload['model'] in IMAGE_ENGINES:
            raw = base64.b64decode(result['png_base64'],validate=True)
            if len(raw)>12*1024**2 or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
                raise Unavailable('The model did not return a valid PNG.')
            if (int.from_bytes(raw[16:20],'big')!=request['width'] or
                    int.from_bytes(raw[20:24],'big')!=request['height']):
                raise Unavailable('Unexpected output dimensions.')
            detail = '{width} × {height} · {steps} steps · Seed {seed}'.format(**request)
            return {'png':result['png_base64'], 'detail':detail}
        if not isinstance(result.get('text'),str) or not result['text'].strip():
            raise Unavailable('The model returned empty text.')
        return {'text':result['text']}
    finally:
        _terminate(child)
        child.stdin.close()
        child.stdout.close()


def _restore():
    if _healthy():
        return True
    if not _wait_for(_free,60):
        return _healthy()
    for _ in range(3):
        if _healthy() or _control('start'):
            return _wait_for(_healthy,300)
        time.sleep(3)
    return _healthy()


def _exclusive(payload, cancelled, probe=False):
    stamp,digest = _check(payload['model'],probe)
    # Separate helpers can briefly overlap when the Mac reconnects. This lock
    # stays held by the detached supervisor through cancellation and recovery.
    fd=os.open(RUNTIME/'.gpu.lock',os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise Unavailable('Another preview is running or Qwen4 is restarting.') from None
        if cancelled():
            raise Unavailable('Private job cancelled.')
        if not _control('stop'):
            raise Unavailable('Qwen4 is busy or unavailable. No model job started.')
        try:
            if not _wait_for(_free,90):
                raise Unavailable('The GPU is still occupied.')
            if cancelled():
                raise Unavailable('Private job cancelled.')
            result=_invoke(payload,cancelled)
        finally:
            if not _restore():
                raise Unavailable('Qwen4 did not restart. Check the GH200 service before retrying.')
        if probe:
            if payload['model']=='mistral' and '42' not in result['text']:
                raise Unavailable('The synthetic text result needs review.')
            tmp=stamp.with_suffix('.new')
            tmp.write_text(digest+'\n')
            tmp.replace(stamp)
        return result


def run(payload,cancel):
    """Parent of the detached supervisor. No prompt in process arguments or logs."""
    _check(payload['model'])
    if cancel.is_set():
        raise Unavailable('Private job cancelled.')
    child = subprocess.Popen(['/usr/bin/python3','-IBS',str(Path(__file__).resolve()),'--dispatch'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                             start_new_session=True,env=ENV,cwd=RUNTIME)
    body=json.dumps(payload,ensure_ascii=False).encode()
    sent=False
    while True:
        if cancel.is_set() and not sent:
            child.terminate()
            sent=True
        try:
            data=child.communicate(body,timeout=.5)[0]
            break
        except subprocess.TimeoutExpired:
            body=None
    if child.returncode or not data:
        raise Unavailable('The private supervisor stopped. Check Qwen4 before retrying.')
    result=json.loads(data)
    if 'error' in result:
        raise Unavailable(result['error'])
    return result


def _long_probe(model):
    """A reproducible full-length caption with a non-ASCII final label."""
    options = IMAGE_OPTIONS['moss'] if model == 'moss' else IMAGE_OPTIONS
    first = 'Draw a simple technical diagram of a computer chip on a white grid. '
    block = ('Use a clear grid of rectangular units, carefully aligned edges, uniform spacing '
             'and well separated connections. Keep all marks inside a thin blue border. ')
    last = ' Label the final block “Output”.'
    remaining = options['maxPromptBytes'] - len((first+last).encode('utf-8'))
    prompt = first + (block * (remaining // len(block) + 1))[:remaining] + last
    return dict(model=model,aspect='4:3',steps=20,seed=42,prompt=prompt)


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    parent=os.getppid()
    stopped=False
    def stop(*_):
        nonlocal stopped
        stopped=True
    for sig in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT):
        signal.signal(sig,stop)
    def cancelled():
        return stopped or os.getppid() != parent or parent==1
    long_probe=len(sys.argv)==3 and sys.argv[1]=='--probe-long' and sys.argv[2] in IMAGE_ENGINES
    probe=long_probe or (len(sys.argv)==3 and sys.argv[1]=='--probe' and sys.argv[2] in ENGINES)
    if long_probe:
        payload=_long_probe(sys.argv[2])
        print('Testing',len(payload['prompt'].encode('utf-8')),'UTF-8 bytes',flush=True)
    elif probe:
        payload = (dict(model=sys.argv[2],aspect='4:3',steps=25 if sys.argv[2]=='moss' else 30,
                        prompt='A single red clay sphere on a plain white table, no people or writing.')
                   if sys.argv[2] in IMAGE_ENGINES else dict(model='mistral',effort='low',messages=[
                       {'role':'user','content':'What is six times seven? Reply with the number only.'}]))
    elif sys.argv[1:]==['--dispatch']:
        payload=json.loads(sys.stdin.buffer.read(1024**2))
    else:
        sys.exit('Usage: studio_runner.py --probe image|moss|mistral or --probe-long image|moss')
    try:
        result=_exclusive(payload,cancelled,probe)
    except Unavailable as e:
        result={'error':str(e)}
    except Exception as e:
        if probe:
            print('Probe failure:',type(e).__name__,file=sys.stderr)
        result={'error':'Private generation failed. Check the runtime on GH200.'}
    if probe:
        if 'error' in result:
            sys.exit(result['error'])
        print('Verified',payload['model'],'result and Qwen4 restoration.')
    else:
        print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    main()
