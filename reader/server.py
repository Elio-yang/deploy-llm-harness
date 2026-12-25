#!/usr/bin/env python3
"""Loopback-only public research reader. No arbitrary URL endpoint or persistent state."""
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
PORT = 18083
ORIGINS = frozenset(('http://127.0.0.1:18080', 'http://127.0.0.1:8080'))
HOST = '127.0.0.1:' + str(PORT)
KEY = secrets.token_bytes(32)
LIFETIME = 15 * 60
MAX_REQUEST = 24 * 1024
MAX_RESPONSE = 128 * 1024


def encode(obj):
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=True).encode()


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def issue(record, sites, kind):
    """A short-lived capability for only the links the provider returned."""
    obj = dict(expires=int(time.time()) + LIFETIME, sites=sites, kind=kind,
               candidates=record.pop('candidates', [])[:5], doi=record.get('doi'))
    payload = encode(obj)
    if len(payload) > 12000 or not obj['candidates']:
        return None
    return b64(payload) + '.' + b64(hmac.digest(KEY, payload, hashlib.sha256))


def verify(ticket):
    if not isinstance(ticket, str) or len(ticket) > 16400:
        raise ValueError()
    data, mac = ticket.split('.')
    raw = base64.b64decode(data + '=' * (-len(data) % 4), altchars=b'-_', validate=True)
    if b64(raw) != data or not hmac.compare_digest(mac, b64(hmac.digest(KEY, raw, hashlib.sha256))):
        raise ValueError()
    record = json.loads(raw)
    if record['expires'] <= time.time():
        raise ValueError()
    return record


def validate(path, data):
    if not isinstance(data, dict):
        raise ValueError()
    if path == '/search' and set(data) == {'kind', 'query', 'sites'}:
        if data['kind'] not in ('web', 'paper', 'doi') or not isinstance(data['query'], str):
            raise ValueError()
        if not isinstance(data['sites'], list) or (data['kind'] != 'web' and data['sites']):
            raise ValueError()
        if len(data['query']) > 400 or len(data['sites']) > 12 or not all(
                isinstance(site, str) and len(site) <= 253 for site in data['sites']):
            raise ValueError()
        return data
    if path == '/read' and set(data) == {'ticket', 'focus'}:
        focus = data['focus']
        if not isinstance(focus, str) or not focus.isprintable() or len(focus) > 400:
            raise ValueError()
        return dict(verify(data['ticket']), focus=focus)
    raise ValueError()


def worker(conn, path, params):
    # Jobs have no access to the ticket key, listening socket or chat service
    # credentials. Send data on stdin only. Disconnection cancels the worker.
    cmd = ['/usr/bin/setpriv', '--no-new-privs', '--inh-caps=-all', '--ambient-caps=-all',
           '/usr/bin/python3', '-IBS', str(HERE / 'worker.py')]
    deadline = time.monotonic() + (14 if path == '/search' else 24)
    with subprocess.Popen(cmd, env={'LANG':'C.UTF-8', 'PATH':'/usr/bin:/bin'},
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          cwd='/', start_new_session=True) as process:
        try:
            body = encode([path, params])
            while time.monotonic() < deadline:
                try:
                    output, _ = process.communicate(input=body, timeout=0.2)
                    if process.returncode or len(output) > MAX_RESPONSE:
                        return {'error': 'unavailable'}
                    return json.loads(output)
                except subprocess.TimeoutExpired:
                    body = None
                    try:
                        if not conn.recv(1, socket.MSG_DONTWAIT | socket.MSG_PEEK):
                            raise ConnectionAbortedError()
                    except (BlockingIOError, socket.timeout):
                        pass
            return {'error': 'timeout'}
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()


class Gateway(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'
    server_version = 'QwenReader'
    sys_version = ''

    def log_message(self, *args):
        pass

    def send_error(self, code, *args, **kwargs):
        self.reply(code)

    def reply(self, status, payload=None):
        self.close_connection = True
        raw = encode(payload) if payload is not None else b''
        if len(raw) > MAX_RESPONSE:
            status, raw = 502, b'{"error":"too_large"}'
        self.send_response(status)
        if getattr(self, 'accepted', False):
            self.send_header('Access-Control-Allow-Origin', self.headers['Origin'])
            self.send_header('Vary', 'Origin')
            if self.command == 'OPTIONS':
                self.send_header('Access-Control-Allow-Methods', 'GET, POST')
                self.send_header('Access-Control-Allow-Headers', 'content-type, x-qwen-reader')
                self.send_header('Access-Control-Max-Age', '120')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def allowed(self):
        self.accepted = (self.headers.get_all('Host') == [HOST] and
                         len(self.headers.get_all('Origin', [])) == 1 and
                         self.headers.get('Origin') in ORIGINS)
        return self.accepted

    def do_OPTIONS(self):
        if not self.allowed() or self.path not in ('/search', '/read', '/ready'):
            return self.reply(403)
        self.reply(204)

    def do_GET(self):
        if not self.allowed() or self.path != '/ready':
            return self.reply(403)
        self.reply(200, {'reader': 1})

    def do_POST(self):
        if not self.allowed() or self.path not in ('/search', '/read'):
            return self.reply(403)
        if (self.headers.get_all('X-Qwen-Reader') != ['1'] or
                self.headers.get_content_type() != 'application/json' or
                self.headers.get('Transfer-Encoding') or
                len(self.headers.get_all('Content-Length', [])) != 1):
            return self.reply(400)
        try:
            length = int(self.headers['Content-Length'])
            if not 0 < length <= MAX_REQUEST:
                return self.reply(413)
            data = json.loads(self.rfile.read(length))
            params = validate(self.path, data)
        except (ValueError, RecursionError, TypeError):
            return self.reply(400, {'error': 'invalid_request'})
        self.connection.setblocking(True)
        try:
            response = worker(self.connection, self.path, params)
            if self.path == '/search' and 'results' in response:
                for row in response['results']:
                    row['ticket'] = issue(row, params['sites'], params['kind'])
        except ConnectionError:
            return
        except Exception:
            return self.reply(502, {'error': 'unavailable'})
        self.connection.settimeout(5)
        self.reply(200, response)


class Reader(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    request_queue_size = 12
    capacity = threading.BoundedSemaphore(6)

    def process_request(self, request, client_address):
        request.settimeout(5)
        if not self.capacity.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.capacity.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.capacity.release()

    def handle_error(self, request, client_address):
        pass


if __name__ == '__main__':
    os.umask(0o077)
    if os.getuid() == 0:
        sys.exit('Use an unprivileged account.')
    with Reader(('127.0.0.1', PORT), Gateway) as server:
        server.serve_forever()
