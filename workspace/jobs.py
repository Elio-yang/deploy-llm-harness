"""Single in-memory OpenCode run for one authenticated workspace helper.

The adapter only receives the prompt, allowed tool names and synchronous
callbacks. This module has no way to execute tools. The authenticated frame
polls for proposals, obtains any required approval, uses /tool, then replies
with the outcome. Losing the grant or the polling client cancels the run.
"""
from collections import deque
import re
from threading import Condition, Lock, Thread
import time
import unicodedata
from uuid import uuid4

import permissions
from projects import ProjectError, validate_path

IDLE_SECONDS = 120
MAX_SECONDS = 300
MAX_CALLS = 12
MAX_PROMPT = 64 * 1024
MAX_ANSWER = 128 * 1024
_UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')
_ACTIONS = {
    'start': {'prompt', 'effort'}, 'reply': {'call', 'result'},
    'poll': set(), 'cancel': set(),
}
_TOOL_FIELDS = {
    'list_files': set(), 'read_file': {'path'}, 'write_file': {'path', 'content'},
    'edit_file': {'path', 'old_text', 'new_text'}, 'run_command': {'command'},
}
_ADAPTER_ERRORS = frozenset(('invalid_request', 'cancelled', 'timeout', 'quota',
                             'adapter_unavailable', 'adapter_failed', 'model_failed', 'tool_denied'))


def _text(value, max_bytes):
    if type(value) is not str or len(value) > max_bytes or '\0' in value:
        raise ValueError()
    if len(value.encode('utf-8')) > max_bytes:
        raise ValueError()


def _uuid(value):
    if type(value) is not str or not _UUID.fullmatch(value):
        raise ValueError()


def _arguments(name, args):
    if type(args) is not dict:
        raise ValueError()
    args = args.copy()
    if args.keys() != _TOOL_FIELDS[name]:
        raise ValueError()
    if 'path' in args:
        validate_path(args['path'])
    for key, value in args.items():
        _text(value, 16384 if key == 'command' else 256 * 1024)
        if key in ('command', 'old_text') and not value.strip():
            raise ValueError()
        if key in ('old_text', 'new_text') and len(value) > 65536:
            raise ValueError()
        # Approval must show the actual proposal, without terminal or bidi controls.
        whitespace = '\t\n\r' if key in ('old_text', 'new_text') else '\t\n'
        if any(ch not in whitespace and unicodedata.category(ch) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp')
               for ch in value):
            raise ValueError()
    return args


def _result(obj):
    if type(obj) is not dict:
        raise ValueError()
    if obj.keys() == {'error'}:
        if type(obj['error']) is not str or not re.fullmatch('[a-z][a-z_]{0,47}', obj['error']):
            raise ValueError()
        return obj.copy()
    if obj.keys() - {'output', 'exit_code', 'truncated', 'changed', 'rolled_back'}:
        raise ValueError()
    _text(obj.get('output'), 256 * 1024)
    for key in ('truncated', 'rolled_back'):
        if key in obj and type(obj[key]) is not bool:
            raise ValueError()
    if 'exit_code' in obj and (type(obj['exit_code']) is not int or abs(obj['exit_code']) > 255):
        raise ValueError()
    clean = obj.copy()
    if 'changed' in obj:
        if type(obj['changed']) is not list or len(obj['changed']) > 512:
            raise ValueError()
        clean['changed'] = [validate_path(p) for p in obj['changed']]
    return clean


def _request(data):
    if type(data) is not dict or type(data.get('action')) is not str:
        raise ValueError()
    action = data['action']
    if action not in _ACTIONS:
        raise ValueError()
    fields = {'action', 'grant', 'run', 'chat'} | _ACTIONS[action]
    if action == 'start' and 'effort' not in data:
        fields.remove('effort')
    if data.keys() != fields:
        raise ValueError()
    _uuid(data['chat'])
    _uuid(data['run'])
    _text(data['grant'], 128)
    if not data['grant']:
        raise ValueError()
    if action == 'start':
        _text(data['prompt'], MAX_PROMPT)
        if not data['prompt'].strip() or data.get('effort', 'xhigh') not in ('off', 'low', 'high', 'xhigh'):
            raise ValueError()
    if action == 'reply':
        _uuid(data['call'])
        return _result(data['result'])
    return None


class _Run:
    def __init__(self, run_id, grant):
        self.id = run_id
        self.grant = grant
        self.allowed = permissions.READ
        if grant.mode != 'read':
            self.allowed = self.allowed | permissions.CHANGE
        self.last = time.monotonic()
        self.deadline = self.last + MAX_SECONDS
        self.lock = Lock()
        self.count = 0
        self.denied = False
        self.failure = None
        self.call = self.reply = self.outcome = None


class Jobs:
    """Nonblocking HTTP-side handoff. The caller authenticates the grant."""

    def __init__(self, stop):
        self.stop = stop
        self.cv = Condition()
        self.current = None
        self.recent = deque(maxlen=128)
        self.worker = None

    def _inactive(self, job):
        return (self.current is not job or self.stop.is_set() or job.grant.revoked.is_set()
                or time.monotonic() - job.last >= IDLE_SECONDS)

    def _cancelled(self, job):
        with self.cv:
            if self._inactive(job):
                job.failure = 'cancelled'
            elif time.monotonic() >= job.deadline:
                job.failure = 'timeout'
            return bool(job.failure)

    def _tool(self, job, name, args):
        # Some agents propose multiple calls concurrently. There can only be
        # one approval on screen, so serialize the entire callback rendezvous.
        with job.lock:
            with self.cv:
                if self._cancelled(job) or job.outcome is not None:
                    return {'error': 'cancelled'}
                job.count += 1
                if job.count > MAX_CALLS:
                    job.failure = 'quota'
                    return {'error': 'quota'}
                if job.denied or type(name) is not str or name not in job.allowed:
                    return {'error': 'denied'}
            try:
                arguments = _arguments(name, args)
            except (ValueError, ProjectError):
                return {'error': 'invalid_arguments'}
            with self.cv:
                if self._cancelled(job):
                    return {'error': 'cancelled'}
                job.call = {'id': str(uuid4()), 'name': name, 'args': arguments}
                while not self._cancelled(job) and job.reply is None:
                    self.cv.wait(0.1)
                result = job.reply
                job.call = job.reply = None
                if job.failure:
                    return {'error': job.failure}
                if result.get('error') in ('denied', 'cancelled'):
                    # Match the browser's end-of-run denial policy, even if the
                    # planner asks for multiple tools in one generation.
                    job.denied = True
                return result

    def _drive(self, job, prompt, effort):
        outcome = {'error': 'adapter_failed'}
        try:
            import opencode_adapter as adapter
            try:
                answer = adapter.run(
                    prompt, lambda name, args: self._tool(job, name, args),
                    allowed_tools=job.allowed, effort=effort,
                    cancelled=lambda: self._cancelled(job),
                    timeout=min(240, MAX_SECONDS),
                )
                _text(answer, MAX_ANSWER)
                if answer.strip():
                    outcome = {'answer': answer}
            except adapter.AdapterError as exc:
                if type(exc.code) is str and exc.code in _ADAPTER_ERRORS:
                    outcome = {'error': exc.code}
            except ValueError:
                outcome = {'error': 'invalid_request'}
        except ImportError:
            outcome = {'error': 'adapter_unavailable'}
        except Exception:
            # Exceptions may describe prompts, credentials or private file paths.
            pass
        finally:
            with self.cv:
                self._cancelled(job)
                job.call = job.reply = None
                job.outcome = {'error': job.failure} if job.failure else outcome
                self.cv.notify_all()
                # An abandoned completion should disappear without another HTTP request.
                while not self._inactive(job) and job.failure != 'cancelled':
                    self.cv.wait(0.25)
                if self.current is job:
                    self.current = None
                self.cv.notify_all()

    def step(self, data, grant):
        try:
            result = _request(data)
        except (ValueError, ProjectError):
            return {'error': 'invalid_request'}
        if (getattr(grant, 'engine', None) != 'opencode' or grant.chat != data['chat']
                or grant.mode not in permissions.MODES):
            return {'error': 'denied'}
        with self.cv:
            if self.stop.is_set() or grant.revoked.is_set():
                return {'error': 'expired'}
            job = self.current
            action = data['action']
            if action == 'start':
                if job is not None:
                    return {'error': 'busy'}
                if data['run'] in self.recent:
                    return {'error': 'expired'}
                self.current = job = _Run(data['run'], grant)
                self.recent.append(job.id)
                self.worker = Thread(target=self._drive, daemon=True,
                                     args=(job, data['prompt'], data.get('effort', 'xhigh')))
                try:
                    self.worker.start()
                except RuntimeError:
                    self.current = None
                    return {'error': 'adapter_unavailable'}
                return {'waiting': True}
            if job is None or job.grant is not grant or job.id != data['run']:
                return {'error': 'expired'}
            if action == 'cancel':
                job.failure = 'cancelled'
                job.call = job.reply = job.outcome = None
                self.cv.notify_all()
                return {'cancelled': True}
            if action == 'reply' and (not job.call or data['call'] != job.call['id']):
                return {'error': 'invalid_call'}
            if self._cancelled(job) or job.outcome is not None:
                if job.outcome is not None:
                    self.current = None
                    self.cv.notify_all()
                if job.failure:
                    return {'error': job.failure}
                return job.outcome
            if action == 'reply':
                job.reply = result
                job.call = None
                self.cv.notify_all()
            job.last = time.monotonic()
            if job.call:
                return {'call': {**job.call, 'args': job.call['args'].copy()}}
            return {'waiting': True}
