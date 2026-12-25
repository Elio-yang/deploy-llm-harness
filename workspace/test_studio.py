"""Offline Studio tests. All runner calls use in-memory stubs."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import secrets
import socket
import struct
import sys
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import studio
import test_service

IMAGE = {'model': 'image', 'prompt': 'Synthetic landscape'}
MOSS = {'model': 'moss', 'prompt': 'A diagram of a pipeline'}
VIDEO = {'model': 'video', 'prompt': 'Synthetic video prompt'}
MEDIA = ((IMAGE, 'png'), (MOSS, 'png'), (VIDEO, 'mp4'))
TEXT = {'model': 'mistral', 'messages': [
    {'role': 'user', 'content': 'test'},
    {'role': 'assistant', 'content': 'response'},
    {'role': 'user', 'content': 'follow-up'}], 'effort': 'high'}


def png(width=1, height=1):
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data)))

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    binary = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
              + chunk(b'IDAT', zlib.compress(b'\x00\xff\x00\x7f'))
              + chunk(b'IEND', b''))
    return base64.b64encode(binary).decode('ascii')


def mp4():
    # A synthetic file-type box without any video frames.
    return base64.b64encode(struct.pack('>I4s4sI', 16, b'ftyp', b'isom', 0)).decode('ascii')


class Unavailable(Exception):
    pass


def wait_for(check, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError('Timed out waiting for synthetic job')


class StudioTest(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.fake = SimpleNamespace(
            status=lambda: {name: {'ready': True, 'detail': 'Ready', 'extra': 'internal'}
                            for name in studio.MODELS},
            run=self.run_fake, Unavailable=Unavailable)
        injected = patch.dict(sys.modules, studio_runner=self.fake)
        injected.start()
        self.addCleanup(injected.stop)
        self.stop = Event()
        self.s = studio.Studio(self.stop)
        self.addCleanup(self.s.close)

    def run_fake(self, payload, cancel):
        self.seen.append(payload)
        if payload['model'] == 'mistral':
            return {'text': 'Synthetic reply', 'detail': 'Done'}
        if payload['model'] == 'video':
            return {'mp4': mp4()}
        return {'png': png()}

    def call(self, route, data, status=200):
        code, body = self.s.step('/studio/' + route, data)
        self.assertEqual(code, status)
        return body

    def start(self, payload=TEXT):
        response = self.call('start', payload)
        self.assertEqual(set(response), {'id'})
        self.assertRegex(response['id'], r'^[a-zA-Z0-9_-]{43}$')
        return response

    def finish(self, job):
        self.s.worker.join(timeout=2)
        self.assertFalse(self.s.worker.is_alive())
        return self.call('poll', job)

    def block(self, cancel_completes=True, payload=TEXT):
        self.started = Event()
        self.released = Event()
        self.cancelled = Event()
        self.addCleanup(self.released.set)

        def running(payload, cancel):
            self.started.set()
            while not self.released.wait(.005):
                if cancel.is_set():
                    self.cancelled.set()
                    if cancel_completes:
                        break
            return self.run_fake(payload, cancel)

        self.fake.run = running
        job = self.start(payload)
        self.assertTrue(self.started.wait(timeout=2))
        return job

    def test_status_allowlist_and_missing_runner(self):
        response = self.call('status', {})
        self.assertEqual(response, {
            'busy': False,
            'models': {name: {'ready': True, 'detail': 'Ready'}
                       for name in ('mistral', 'image', 'moss', 'video')}})
        with patch.dict(sys.modules, studio_runner=None):
            self.assertFalse(any(m['ready'] for m in self.call('status', {})['models'].values()))
            self.assertEqual(self.finish(self.start())['state'], 'failed')

    def test_runs_text_and_png(self):
        for effort in ['low', 'high', 'max']:
            payload = dict(TEXT, effort=effort)
            job = self.start(payload)
            result = self.finish(job)
            self.assertEqual(result, {'state': 'done', 'text': 'Synthetic reply', 'detail': 'Done'})
            self.assertEqual(self.seen[-1], payload)
        new = self.start(IMAGE)
        self.assertNotEqual(new, job)
        self.assertEqual(self.finish(new), {'state': 'done', 'png': png()})
        self.assertEqual(self.call('poll', job, 410), {'error': 'expired'})
        self.assertEqual(self.call('status', {})['busy'], False)

    def test_video_requires_positive_readiness(self):
        for info in ({}, {'video': {'ready': 1}}, {'video': {'ready': False, 'detail': 'Unverified'}}):
            self.fake.status = lambda: info
            self.assertFalse(self.call('status', {})['models']['video']['ready'])
            result = self.finish(self.start(VIDEO))
            self.assertEqual(result['state'], 'failed')
            self.assertNotIn('mp4', result)
        self.assertEqual(self.seen, [])

    def test_moss_does_not_fall_back_to_qwen(self):
        self.fake.status = lambda: {'image': {'ready': True}}
        self.assertFalse(self.call('status', {})['models']['moss']['ready'])
        self.assertEqual(self.finish(self.start(MOSS))['state'], 'failed')
        self.assertEqual(self.seen, [])

    def test_video_prompt_limit_and_image_aspects(self):
        payload = dict(VIDEO, prompt='é'*2048)
        self.assertEqual(self.finish(self.start(payload)), {'state': 'done', 'mp4': mp4()})
        self.assertEqual(self.seen[-1], payload)
        for aspect in ('1:1', '4:3', '16:9'):
            payload = dict(IMAGE, aspect=aspect)
            self.assertEqual(self.finish(self.start(payload))['state'], 'done')
            self.assertEqual(self.seen[-1], payload)

    def test_one_shot_media_and_simultaneous_poll(self):
        for payload, key in MEDIA:
            job = self.start(payload)
            self.s.worker.join(timeout=2)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: self.s.step('/studio/poll', job), range(2)))
            self.assertEqual(sorted(status for status, _ in results), [200, 410])
            self.assertEqual(sum(key in body for _, body in results), 1)
            self.assertIsNone(self.s.result)
            self.assertEqual(self.call('poll', job, 410), {'error': 'expired'})
        text = self.start()
        self.assertEqual(self.finish(text), self.call('poll', text))

    def test_unclaimed_media_expires_automatically(self):
        self.assertEqual(studio.MEDIA_TTL, 10)
        for payload, _ in MEDIA:
            with patch.object(studio, 'MEDIA_TTL', .2):
                job = self.start(payload)
                self.s.worker.join(timeout=2)
                wait_for(lambda: self.s.result is None)
                self.call('poll', job, 410)

    def test_cancel_discards_both_pending_and_completed_media(self):
        for payload, _ in MEDIA:
            job = self.block(payload=payload)
            self.assertEqual(self.call('cancel', job), {})
            self.assertTrue(self.cancelled.wait(timeout=2))
            self.assertEqual(self.finish(job), {'state': 'cancelled'})
            self.fake.run = self.run_fake
            job = self.start(payload)
            self.s.worker.join(timeout=2)
            self.assertEqual(self.call('cancel', job), {})
            self.assertEqual(self.call('poll', job), {'state': 'cancelled'})
            self.assertEqual(self.s.result[2], {'state': 'cancelled'})

    def test_image_limit_counts_utf8_bytes(self):
        for base in (IMAGE, MOSS):
            for text in ('x'*16384, '图'*5460+'📐', 'é'*8192):
                self.assertEqual(len(text.encode()), 16384)
                payload = dict(base, prompt=text)
                self.assertEqual(self.finish(self.start(payload))['state'], 'done')
                self.assertEqual(self.seen[-1], payload)
                self.call('start', dict(base, prompt=text+'!'), 400)

    def test_invalid_payloads(self):
        for bad in [
            None, [], {}, dict(IMAGE, prompt=''), dict(IMAGE, prompt='\x00'),
            dict(IMAGE, prompt='\udc00'), dict(IMAGE, prompt='é' * 8193),
            dict(IMAGE, width=10), dict(IMAGE, effort='low'), dict(IMAGE, prompt=False),
            dict(IMAGE, aspect='16:10'), dict(IMAGE, aspect=None),
            dict(MOSS, path='arbitrary'), dict(MOSS, prompt='<lora:other:1>'),
            dict(MOSS, steps=99), dict(MOSS, seed=-1), dict(MOSS, aspect='arbitrary'),
            dict(VIDEO, prompt='é'*2048+'x'), dict(VIDEO, prompt=''), dict(VIDEO, prompt=1),
            dict(VIDEO, prompt='\x00'), dict(VIDEO, aspect='16:9'), dict(VIDEO, frames=1),
            dict(VIDEO, effort='high'), dict(VIDEO, path='movie.mp4'), {'model': 'video'},
            dict(TEXT, effort='xhigh'), dict(TEXT, model='other'), dict(TEXT, messages=[]),
            dict(TEXT, messages=TEXT['messages'][:-1]),
            dict(TEXT, messages=[{'role': 'system', 'content': 'noop'}]),
            dict(TEXT, messages=[{'role': 'tool', 'content': 'noop'}]),
            dict(TEXT, messages=[{'role': 'user', 'content': ['test']}]),
            dict(TEXT, messages=[{'role': 'user', 'content': 'hello', 'meta': 3}]),
            dict(TEXT, messages=[{'role': 'user', 'content': 'x'}] * 129),
            dict(TEXT, messages=[{'role': 'user', 'content': 'é' * 16385}] * 2),
        ]:
            self.call('start', bad, 400)
        for route in ('poll', 'cancel'):
            for data in [None, {}, {'id': 'x'}, {'id': 76}, {'id': 'x'*43, 'extra': 1}]:
                self.call(route, data, 400)
            self.call(route, {'id': secrets.token_urlsafe(32)}, 410)
        self.call('status', {'chat': None}, 400)
        self.call('other', {}, 400)
        with self.assertRaises(ValueError):
            studio.unique_fields([('token','x'), ('token','y')])
        self.assertEqual(self.seen, [])

    def test_exclusive_until_cancel_acknowledged(self):
        job = self.block(cancel_completes=False)
        self.assertTrue(self.call('status', {})['busy'])
        self.assertEqual(self.call('poll', job), {'state': 'running'})
        self.call('start', IMAGE, 409)
        self.call('cancel', {'id': secrets.token_urlsafe(32)}, 410)
        self.assertEqual(self.call('cancel', job), {})
        self.assertTrue(self.cancelled.wait(timeout=2))
        self.call('start', IMAGE, 409)
        self.assertEqual(self.call('poll', job), {'state': 'cancelled'})
        self.released.set()
        self.assertEqual(self.finish(job), {'state': 'cancelled'})
        self.assertFalse(self.call('status', {})['busy'])

    def test_cancel_completed_result(self):
        job = self.start()
        self.assertEqual(self.finish(job)['state'], 'done')
        self.assertEqual(self.call('cancel', job), {})
        self.assertEqual(self.call('poll', job), {'state': 'cancelled'})

    def test_abandoned_worker_expires_without_poll(self):
        job = self.block()
        with self.s.lock:
            self.s.active.last_poll -= studio.POLL_IDLE + 1
        self.assertTrue(self.cancelled.wait(timeout=2))
        self.s.worker.join(timeout=2)
        self.call('poll', job, 410)
        self.assertIsNone(self.s.result)

    def test_ttl_clears_without_polling(self):
        with patch.object(studio, 'RESULT_TTL', .2):
            job = self.start()
            self.assertEqual(self.finish(job)['state'], 'done')
            wait_for(lambda: self.s.result is None)
            self.call('poll', job, 410)

    def test_stop_cancels_running_job(self):
        job = self.block()
        self.stop.set()
        self.assertTrue(self.cancelled.wait(timeout=2))
        self.s.worker.join(timeout=2)
        self.call('poll', job, 410)
        self.call('start', IMAGE, 410)
        self.assertIsNone(self.s.result)

    def test_bad_outputs(self):
        for payload, response in [
            (TEXT, {'text': 'x' * (studio.MAX_TEXT+1)}), (TEXT, {'text': ''}),
            (TEXT, {'png': png()}), (TEXT, {'text': 'ok', 'debug': 'internal'}),
            (IMAGE, {'png': 'not base64'}), (IMAGE, {'png': png(8000, 8000)}),
            (IMAGE, {'png': base64.b64encode(b'<script>').decode()}),
            (IMAGE, {'png': png(), 'text': 'unexpected'}),
            (VIDEO, {'mp4': png()}), (VIDEO, {'mp4': b'not a string'}),
            (VIDEO, {'mp4': mp4() + '!'}), (VIDEO, {'png': png()}),
            (VIDEO, {'mp4': mp4(), 'png': png()}),
            (VIDEO, {'mp4': base64.b64encode(b'ftyp' + bytes(16)).decode()}),
            (VIDEO, {'mp4': base64.b64encode(b'\x00\x00\x00\x80ftypisom' + bytes(4)).decode()}),
        ]:
            self.fake.run = lambda payload, cancel: response
            self.assertEqual(self.finish(self.start(payload)),
                             {'state': 'failed', 'detail': studio._FAILED})
        with patch.object(studio, 'MAX_PNG', 32):
            self.fake.run = self.run_fake
            self.assertEqual(self.finish(self.start(IMAGE))['state'], 'failed')
        self.assertEqual(studio.MAX_MP4, 32 << 20)
        with patch.object(studio, 'MAX_MP4', 15):
            self.assertEqual(self.finish(self.start(VIDEO))['state'], 'failed')

    def test_media_failure_logs_nothing(self):
        def broken(payload, cancel):
            raise RuntimeError('sensitive runner diagnostics: ' + payload['prompt'])

        self.fake.run = broken
        for payload, _ in MEDIA:
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                result = self.finish(self.start(payload))
            self.assertEqual(result, {'state':'failed', 'detail':studio._FAILED})
            self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))

    def test_runner_error_redaction(self):
        for cls, detail in [(Unavailable, 'This model is not installed.'),
                            (RuntimeError, 'private-diagnostic-marker')]:
            def fail(*args):
                raise cls(detail)
            self.fake.run = self.fake.status = fail
            response = self.call('status', {})
            self.assertNotIn('private-diagnostic-marker', str(response))
            expected = detail if cls == Unavailable else studio._FAILED
            self.assertEqual(self.finish(self.start()), {'state': 'failed', 'detail': expected})

    def test_private_http_boundary(self):
        # The helper runs on a disposable Unix socket. No model, network
        # service, project data, or interactive login is used.
        web = test_service.ServiceTest()
        web.setUp()
        self.addCleanup(web.tearDown)
        web.post('/delete', {'chat': web.chat})
        self.assertEqual(web.store.list_projects(), [])
        self.assertEqual(web.http('GET', '/studio/status')[0], 404)
        # Send headers only on early rejection paths. The gateway may
        # close after an auth or length error before a body is written.
        def rejected(route, status, *, host=test_service.server.HOST,
                     origin=test_service.server.ORIGIN, token=None, size=2):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(5)
                sock.connect(str(web.address))
                request = (f'POST /studio/{route} HTTP/1.0\r\n'
                           f'Host: {host}\r\nOrigin: {origin}\r\n'
                           'Content-Type: application/json\r\n'
                           f'Authorization: Bearer {web.token if token is None else token}\r\n'
                           f'Content-Length: {size}\r\n\r\n')
                sock.sendall(request.encode('ascii'))
                line = sock.makefile('rb')
                with line:
                    self.assertEqual(int(line.readline(256).split()[1]), status)

        for route in ('status', 'start', 'poll', 'cancel'):
            rejected(route, 403, origin=test_service.server.PARENT)
            rejected(route, 403, host='example.invalid')
            rejected(route, 403, token='')
        self.assertEqual(self.seen, [])
        rejected('start', 413, size=studio.MAX_REQUEST+1)
        web.post('/studio/status', {'chat': web.chat}, 400)
        # A concurrent project action must not gate private mode.
        with web.s.operations:
            job = web.post('/studio/start', TEXT)
            web.s.studio.worker.join(timeout=2)
            self.assertEqual(web.post('/studio/poll', job)['text'], 'Synthetic reply')
            self.assertEqual(web.post('/studio/cancel', job), {})
        self.assertEqual(web.store.list_projects(), [])
        self.assertEqual(len(self.seen), 1)
        for payload, key in MEDIA:
            before = set(web.root.rglob('*'))
            job = web.post('/studio/start', payload)
            web.s.studio.worker.join(timeout=2)
            self.assertIn(key, web.post('/studio/poll', job))
            self.assertIsNone(web.s.studio.result)
            self.assertEqual(web.post('/studio/poll', job, 410), {'error':'expired'})
            self.assertEqual(web.store.list_projects(), [])
            self.assertEqual(set(web.root.rglob('*')), before)


if __name__ == '__main__':
    unittest.main()
