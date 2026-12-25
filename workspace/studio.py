"""One ephemeral private model job per authenticated workspace helper."""
import base64
import json
from pathlib import Path
import re
import secrets
import struct
from threading import Event, Lock, Thread
import time


OUTPUT = {'mistral': 'text', 'image': 'png', 'moss': 'png', 'video': 'mp4'}
MODELS = tuple(OUTPUT)
MAX_MESSAGES = 128
MAX_INPUT = 64 << 10
IMAGE_OPTIONS = json.loads((Path(__file__).resolve().parent/'web/image-options.json').read_text())
MAX_PROMPT = IMAGE_OPTIONS['maxPromptBytes']
MAX_VIDEO_PROMPT = 4096
MAX_TEXT = 256 << 10
MAX_PNG = 12 << 20
MAX_MP4 = 32 << 20
MAX_REQUEST = 512 << 10
POLL_IDLE = 150
RESULT_TTL = 60
MEDIA_TTL = 10
_UNAVAILABLE = 'Private model runner is unavailable.'
_FAILED = 'The model could not complete this request.'


def unique_fields(pairs):
    """Disallow ambiguous repeated fields even in a message object."""
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError()
    return obj


def _length(text, limit):
    if (type(text) is not str or len(text) > limit or not text.strip()
            or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', text)):
        raise ValueError()
    size = len(text.encode('utf-8'))
    if size > limit:
        raise ValueError()
    return size


def _payload(data):
    if data.get('model') == 'video' and data.keys() == {'model', 'prompt'}:
        _length(data['prompt'], MAX_VIDEO_PROMPT)
        return data.copy()
    if data.get('model') in ('image','moss'):
        if 'prompt' not in data or data.keys() - {'prompt', 'model', 'aspect', 'steps', 'seed'}:
            raise ValueError()
        opts = IMAGE_OPTIONS['moss'] if data['model']=='moss' else IMAGE_OPTIONS
        _length(data['prompt'], opts['maxPromptBytes'])
        if data['model']=='moss' and re.search(r'<\s*(?:lora|lyco|embedding|controlnet)\s*:',data['prompt'],re.I):
            raise ValueError()
        aspect = data.get('aspect', '1:1')
        steps = data.get('steps', opts['defaultSteps'])
        seed = data.get('seed', 0)
        if (type(aspect) is not str or aspect not in opts['aspects']
                or type(steps) is not int or not opts['minSteps'] <= steps <= opts['maxSteps']
                or type(seed) is not int or not 0 <= seed <= opts['maxSeed']):
            raise ValueError()
        return data.copy()
    if (data.get('model') != 'mistral' or data.keys() != {'model', 'messages', 'effort'}
            or data['effort'] not in ('low', 'high', 'max')):
        raise ValueError()
    items = data['messages']
    if type(items) is not list or not 1 <= len(items) <= MAX_MESSAGES:
        raise ValueError()
    messages = []
    remaining = MAX_INPUT
    for entry in items:
        if (type(entry) is not dict or entry.keys() != {'role', 'content'}
                or entry['role'] not in ('user', 'assistant')):
            raise ValueError()
        remaining -= _length(entry['content'], remaining)
        messages.append(entry.copy())
    if messages[-1]['role'] != 'user':
        raise ValueError()
    return {'model': 'mistral', 'messages': messages, 'effort': data['effort']}


def _detail(text, default):
    if type(text) is not str:
        return default
    text = ' '.join(text[:512].split())
    return text if text and text.isprintable() else default


def _models():
    try:
        import studio_runner
        info = studio_runner.status()
    except Exception:
        info = {}
    result = {}
    for name in MODELS:
        item = info.get(name) if type(info) is dict else None
        item = item if type(item) is dict else {}
        ready = item.get('ready') is True
        result[name] = dict(ready=ready, detail=_detail(item.get('detail'), 'Ready' if ready else _UNAVAILABLE))
    return result


def _png(value):
    if type(value) is not str or len(value) > 4 * ((MAX_PNG + 2) // 3):
        raise ValueError()
    raw = base64.b64decode(value, validate=True)
    if (len(raw) > MAX_PNG or len(raw) < 45
            or not raw.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR')
            or not raw.endswith(b'\x00\x00\x00\x00IEND\xaeB\x60\x82')):
        raise ValueError()
    width, height = struct.unpack_from('>II', raw, 16)
    if not (1 <= width <= 8192 and 1 <= height <= 8192 and width * height <= 16777216):
        raise ValueError()


def _mp4(value):
    if type(value) is not str or len(value) > 4 * ((MAX_MP4 + 2) // 3):
        raise ValueError()
    raw = base64.b64decode(value, validate=True)
    # The runner produces a regular file-type box with brand and minor version.
    if (len(raw) > MAX_MP4 or raw[4:8] != b'ftyp'
            or not 16 <= int.from_bytes(raw[:4], 'big') <= len(raw)):
        raise ValueError()


def _generate(payload, cancel):
    try:
        import studio_runner
    except ImportError:
        return {'state': 'failed', 'detail': _UNAVAILABLE}
    if cancel.is_set():
        return {'state': 'cancelled'}
    output = OUTPUT[payload['model']]
    if payload['model'] in ('video','moss'):
        info = _models()[payload['model']]
        if not info['ready']:
            return {'state': 'failed', 'detail': info['detail']}
        if cancel.is_set():
            return {'state': 'cancelled'}
    try:
        result = studio_runner.run(payload, cancel)
    except studio_runner.Unavailable as exc:
        return {'state': 'failed', 'detail': _detail(str(exc), _UNAVAILABLE)}
    if cancel.is_set():
        return {'state': 'cancelled'}
    if type(result) is not dict or result.keys() - {output, 'detail'} or output not in result:
        raise ValueError()
    if output == 'png':
        _png(result[output])
    elif output == 'mp4':
        _mp4(result[output])
    else:
        _length(result[output], MAX_TEXT)
    body = {'state': 'done', output: result[output]}
    if detail := _detail(result.get('detail'), ''):
        body['detail'] = detail
    return body


class _Job:
    def __init__(self):
        self.id = secrets.token_urlsafe(32)
        self.cancel = Event()
        self.state = 'queued'
        self.last_poll = time.monotonic()
        self.expired = False


class Studio:
    """No references to the project store, chat grant, browser keys or tool APIs.

    A cancelled worker keeps the GPU slot until its runner actually exits.
    Media is delivered once, and expires even if the browser never polls.
    No prompt or generated file is saved by the broker.
    """
    def __init__(self, stop):
        self.stop = stop
        self.lock = Lock()
        self.active = self.result = None
        self.worker = self.watch = None

    def _expire(self):
        now = time.monotonic()
        if self.result and (self.stop.is_set() or now >= self.result[1]):
            self.result = None
        job = self.active
        if job and (self.stop.is_set() or now - job.last_poll >= POLL_IDLE):
            job.expired = True
            job.cancel.set()

    def _monitor(self):
        while True:
            self.stop.wait(0.25)
            with self.lock:
                self._expire()
                if self.stop.is_set() or (not self.active and not self.result):
                    self.watch = None
                    return

    def _run(self, job, payload):
        with self.lock:
            self._expire()
            job.state = 'running'
        try:
            body = None if job.cancel.is_set() else _generate(payload, job.cancel)
        except BaseException:
            # Do not leak exception details or allow a runner's SystemExit
            # to strand the job slot without a final state.
            body = {'state': 'failed', 'detail': _FAILED}
        finally:
            with self.lock:
                self._expire()
                self.active = None
                if not job.expired and not self.stop.is_set():
                    if job.cancel.is_set():
                        body = {'state': 'cancelled'}
                    ttl = MEDIA_TTL if 'png' in body or 'mp4' in body else RESULT_TTL
                    self.result = (job.id, time.monotonic() + ttl, body)

    def _start(self, payload):
        if self.active:
            return 409, {'error': 'busy'}
        job = _Job()
        self.result = None
        self.active = job
        try:
            if self.watch is None:
                self.watch = Thread(target=self._monitor, daemon=True)
                self.watch.start()
            self.worker = Thread(target=self._run, args=(job, payload), daemon=True)
            self.worker.start()
        except RuntimeError:
            if not self.watch.is_alive():
                self.watch = None
            self.active = self.worker = None
            return 503, {'error': 'adapter_unavailable'}
        return 200, {'id': job.id}

    def step(self, path, data):
        if type(data) is not dict:
            return 400, {'error': 'invalid_request'}
        if path == '/studio/status' and not data:
            # Import and status checks may touch remote storage. Never hold
            # either the studio lock or the project operation lock over I/O.
            models = _models()
            with self.lock:
                self._expire()
                return 200, {'models': models, 'busy': self.active is not None}
        if path == '/studio/start':
            try:
                payload = _payload(data)
            except ValueError:
                return 400, {'error': 'invalid_request'}
            with self.lock:
                self._expire()
                if self.stop.is_set():
                    return 410, {'error': 'expired'}
                return self._start(payload)
        if (path not in ('/studio/poll', '/studio/cancel') or data.keys() != {'id'}
                or type(data['id']) is not str or not re.fullmatch('[A-Za-z0-9_-]{43}', data['id'])):
            return 400, {'error': 'invalid_request'}
        cancel = path == '/studio/cancel'
        with self.lock:
            self._expire()
            job = self.active
            if job and not job.expired and job.id == data['id']:
                if cancel:
                    job.cancel.set()
                    return 200, {}
                job.last_poll = time.monotonic()
                return 200, {'state': 'cancelled' if job.cancel.is_set() else job.state}
            if self.result and self.result[0] == data['id']:
                if cancel:
                    self.result = (self.result[0], self.result[1], {'state': 'cancelled'})
                    return 200, {}
                body = self.result[2]
                if 'png' in body or 'mp4' in body:
                    # Consume under the same lock as poll/cancel. Even two
                    # simultaneous polls cannot obtain the same payload.
                    self.result = None
                return 200, body.copy()
            return 410, {'error': 'expired'}

    def close(self):
        self.stop.set()
        with self.lock:
            self._expire()
            worker = self.worker
        if worker:
            worker.join(timeout=6)
