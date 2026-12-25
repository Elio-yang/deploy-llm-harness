#!/usr/bin/python3
"""Authenticated single-account workspace service. Never binds a network socket."""
import base64
import binascii
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import socketserver
import stat
import sys
from threading import BoundedSemaphore, Event, Lock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import projects
from permissions import Permissions, Denied
import sandbox
import studio

HOST = '127.0.0.1:18084'
ORIGIN = 'http://' + HOST
PARENT = 'http://127.0.0.1:18080'
ASSETS = {'/image-options.json': ('image-options.json', 'application/json'),
          '/': ('index.html', 'text/html; charset=utf-8'),
          '/diff.min.js': ('diff.min.js', 'text/javascript'),
          '/diff-view.js': ('diff-view.js', 'text/javascript'),
          '/workspace.css': ('workspace.css', 'text/css'),
          '/workspace.js': ('workspace.js', 'text/javascript'),
          '/qwen.svg': ('qwen.svg', 'image/svg+xml')}
MAX_BODY = 12 << 20
MAX_TEXT = 64000
CSP = ("default-src 'none'; frame-ancestors " + PARENT + "; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; object-src 'none'; script-src 'self'; "
       "style-src 'self'; img-src 'self' blob:; frame-src 'none'")


class Invalid(Exception):
    pass


def fields(data, *names):
    if not isinstance(data, dict) or set(data) != set(names):
        raise Invalid()


def relative(value):
    projects.validate_path(value)
    return value


def check_chat(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', value):
        raise Invalid()


def listing(files):
    return {'exists': True, 'bytes': sum(map(len, files.values())),
            'files': [{'path': p, 'size': len(files[p])} for p in sorted(files)]}


def done(connection, stop):
    if stop.is_set():
        return True
    try:
        return bool(select.select([connection], [], [], 0)[0]) and not connection.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


def tools(store, chat, files, spec, cancelled):
    fields(spec, 'chat', 'name', 'args')
    name, args = spec['name'], spec['args']
    if name == 'list_files':
        fields(args)
        text = json.dumps(listing(files), ensure_ascii=False, separators=(',', ':'))
        return {'output': text[:MAX_TEXT], 'truncated': len(text) > MAX_TEXT}
    if name == 'read_file':
        fields(args, 'path')
        content = files.get(relative(args['path']))
        if content is None:
            return {'error': 'not_found'}
        try:
            text = content.decode('utf-8')
            if '\0' in text:
                return {'error': 'binary_file'}
        except UnicodeError:
            return {'error': 'binary_file'}
        return {'output': text[:MAX_TEXT], 'truncated': len(text) > MAX_TEXT}
    if name == 'edit_file':
        fields(args, 'path', 'old_text', 'new_text')
        path = relative(args['path'])
        before, after = args['old_text'], args['new_text']
        if (not all(isinstance(block, str) and len(block) <= 65536 and '\0' not in block
                    for block in (before, after)) or not before.strip()):
            raise Invalid()
        if path not in files:
            return {'error': 'not_found'}
        try:
            original = files[path].decode('utf-8')
        except UnicodeError:
            return {'error': 'binary_file'}
        if '\0' in original:
            return {'error': 'binary_file'}
        offset = original.find(before)
        if offset == -1:
            return {'error': 'no_match'}
        if original.find(before, offset + 1) != -1:
            return {'error': 'ambiguous'}
        if before == after:
            return {'output': 'No change.', 'changed': []}
        if cancelled():
            return {'error': 'cancelled'}
        updated = original[:offset] + after + original[offset + len(before):]
        store.commit(chat, {**files, path: updated.encode('utf-8')})
        line = original.count('\n', 0, offset) + 1
        return {'output': f'Replaced one block at line {line}.', 'changed': [path]}
    if name == 'write_file':
        fields(args, 'path', 'content')
        path = relative(args['path'])
        if not isinstance(args['content'], str) or len(args['content']) > 256 * 1024:
            raise Invalid()
        content = args['content'].encode()
        if cancelled():
            return {'error': 'cancelled'}
        store.commit(chat, {**files, path: content})
        return {'output': f'Wrote {len(content)} bytes.', 'changed': [path]}
    if name == 'run_command':
        fields(args, 'command')
        command = args['command']
        if (not isinstance(command, str) or not command.strip() or len(command.encode()) > 16384
                or any(ord(c)<32 and c not in '\t\n' for c in command)):
            raise Invalid()
        run = sandbox.run(files, command, cancelled)
        snapshot = run.pop('files')
        projects.validate_files(snapshot)
        if cancelled():
            return {'error': 'cancelled'}
        changed = sorted(k for k in files.keys() | snapshot.keys() if files.get(k) != snapshot.get(k))
        if run['exit_code'] == 0:
            if changed:
                store.commit(chat, snapshot)
            run['changed'] = changed
        else:
            run['changed'] = []
            run['rolled_back'] = True
        return run
    raise Invalid()


def operate(store, route, data, cancelled):
    if not isinstance(data, dict):
        raise Invalid()
    chat = data.get('chat')
    check_chat(chat)
    if route == '/create':
        fields(data, 'chat')
        store.create(chat)
    if route == '/delete':
        fields(data, 'chat')
        store.delete(chat)
        return {'exists': False, 'files': [], 'bytes': 0}
    if route == '/files' and chat not in store.list_projects():
        fields(data, 'chat')
        return {'exists': False, 'files': [], 'bytes': 0}
    files = store.load(chat)
    if route in ('/files','/create'):
        fields(data, 'chat')
        return listing(files)
    if route == '/tool':
        return tools(store, chat, files, data, cancelled)
    path = relative(data.get('path'))
    if route == '/put':
        fields(data, 'chat', 'path', 'data')
        if not isinstance(data['data'], str):
            raise Invalid()
        files[path] = base64.b64decode(data['data'], validate=True)
    elif route in ('/get','/rename','/remove'):
        if path not in files:
            return {'error': 'not_found'}
        if route == '/rename':
            fields(data, 'chat', 'path', 'to')
            target = relative(data['to'])
            if target in files:
                return {'error': 'exists'}
            files[target] = files.pop(path)
        elif route == '/remove':
            fields(data, 'chat', 'path')
            del files[path]
        else:
            fields(data, 'chat', 'path')
            return {'data': base64.b64encode(files[path]).decode('ascii')}
    else:
        raise Invalid()
    if cancelled():
        return {'error':'cancelled'}
    store.commit(chat, files)
    return listing(files)


class Gateway(BaseHTTPRequestHandler):
    server_version = 'QwenWorkspace'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def log_message(self,*args):
        pass

    def send_error(self,code,*args,**kwargs):
        self.respond(code, {'error':'request'})

    def respond(self,code,body=None,content_type='application/json',ready=False):
        self.close_connection = True
        if not isinstance(body,bytes):
            body=json.dumps(body,separators=(',', ':')).encode('ascii') if body is not None else b''
        self.send_response(code)
        for header,value in [('Content-Type',content_type),('Content-Length',str(len(body))),
                             ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),
                             ('Content-Security-Policy',CSP),('Referrer-Policy','no-referrer')]:
            self.send_header(header,value)
        if ready:
            self.send_header('Access-Control-Allow-Origin', PARENT)
            self.send_header('Vary', 'Origin')
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.headers.get_all('Host') != [HOST]:
            return self.respond(403)
        if self.path == '/ready':
            if self.headers.get_all('Origin') != [PARENT]:
                return self.respond(403)
            return self.respond(204,ready=True)
        if self.path not in ASSETS:
            return self.respond(404)
        name,mime=ASSETS[self.path]
        return self.respond(200,(HERE/'web'/name).read_bytes(),mime)

    def do_POST(self):
        service = self.server
        if (self.headers.get_all('Host')!=[HOST] or self.headers.get_all('Origin')!=[ORIGIN]
                or self.headers.get_content_type()!='application/json' or self.headers.get('Transfer-Encoding')
                or len(self.headers.get_all('Content-Length',[]))!=1):
            return self.respond(403,{'error':'denied'})
        login = self.path == '/login'
        if not login:
            auth = self.headers.get_all('Authorization', [])
            if len(auth)!=1 or not hmac.compare_digest(auth[0].encode(), b'Bearer '+service.token):
                return self.respond(403,{'error':'unauthorized'})
        try:
            length = int(self.headers['Content-Length'])
            private_model = self.path.startswith('/studio/')
            limit = MAX_BODY if self.path=='/put' else 1024 if login else 2<<20
            if private_model:
                limit = studio.MAX_REQUEST if self.path=='/studio/start' else 1024
            if not 0 < length <= limit:
                return self.respond(413,{'error':'too_large'})
            data = json.loads(self.rfile.read(length),
                              object_pairs_hook=studio.unique_fields if private_model else None)
            if private_model:
                status, body = service.studio.step(self.path, data)
                return self.respond(status, body)
            if login:
                fields(data,'code')
                if not isinstance(data['code'],str) or not hmac.compare_digest(data['code'].encode(),service.code):
                    return self.respond(403,{'error':'unauthorized'})
                return self.respond(200,{'token':service.token.decode()})
            if not isinstance(data,dict):
                raise Invalid()
            check_chat(data.get('chat'))
            if self.path=='/permission' and data.get('mode')=='off':
                return self.respond(200,service.permissions.change(data))
            if self.path=='/agent':
                grant=service.permissions.require_agent(data)
                if service.jobs is None:
                    return self.respond(503,{'error':'adapter_unavailable'})
                step=service.jobs.step(data,grant)
                return self.respond(400 if 'error' in step else 200,step)
            if not service.operations.acquire(False):
                return self.respond(409,{'error':'busy'})
            try:
                grant = None
                if self.path=='/permission':
                    if data['chat'] not in service.projects.list_projects():
                        raise Denied()
                    result = service.permissions.change(data)
                elif self.path=='/authorize':
                    result = service.permissions.check(data,issue=True)
                else:
                    if self.path=='/tool':
                        grant,data = service.permissions.check(data)
                    elif self.path=='/delete':
                        service.permissions.drop(data['chat'])
                    def cancelled():
                        return (grant is not None and grant.revoked.is_set()) or done(self.connection,service.stop)
                    result = operate(service.projects,self.path,data,cancelled)
            finally:
                service.operations.release()
            return self.respond(400 if 'error' in result else 200,result)
        except (ValueError,TypeError,Invalid,binascii.Error,RecursionError,UnicodeError):
            return self.respond(400,{'error':'invalid_request'})
        except Denied as error:
            return self.respond(403,{'error':error.code})
        except (projects.ProjectError,sandbox.SandboxError) as error:
            return self.respond(400,{'error':error.code})
        except ConnectionError:
            return
        except Exception:
            return self.respond(500,{'error':'job_failed'})


class Service(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address, store, code):
        self.code = code.encode()
        self.token = secrets.token_urlsafe(32).encode()
        self.projects = store
        self.permissions = Permissions()
        self.operations = Lock()
        self.stop = Event()
        self.studio = studio.Studio(self.stop)
        try:
            from jobs import Jobs
        except ImportError:
            self.jobs = None
        else:
            self.jobs = Jobs(self.stop)
        self.slots = BoundedSemaphore(6)
        super().__init__(str(address),Gateway)

    def server_close(self):
        self.studio.close()
        super().server_close()

    def process_request(self,request,client_address):
        request.settimeout(12)
        if not self.slots.acquire(False):
            return self.shutdown_request(request)
        try:
            super().process_request(request,client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self,request,client_address):
        try:
            super().process_request_thread(request,client_address)
        finally:
            self.slots.release()

    def handle_error(self,*args):
        pass


def private(folder):
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise RuntimeError('Expected a private account runtime directory.')


def session(runtime,root,control):
    private(runtime)
    directory=runtime/'qwen-workspace'
    directory.mkdir(mode=0o700,exist_ok=True)
    private(directory)
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError('A workspace SSH helper is already running.') from None
    address=directory/'api.sock'
    try:
        if address.is_socket() and not address.is_symlink():
            address.unlink()
        code=secrets.token_urlsafe(18)
        with Service(address,projects.Projects(root),code) as service:
            os.chmod(address,0o600)
            control.write('\nOpen Workspace in Qwen chat (127.0.0.1:18080).\n'
                          f'Workspace code  {code}\n'
                          'Keep this SSH window open. Press Enter or Ctrl+C here to disconnect.\n')
            control.flush()
            service.timeout=0.25
            for sig in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT):
                signal.signal(sig,lambda *_: service.stop.set())
            while not service.stop.is_set() and not select.select([sys.stdin],[],[],0)[0]:
                service.handle_request()
            service.stop.set()
            if service.jobs is not None and service.jobs.worker:
                service.jobs.worker.join(timeout=6)
            if service.operations.acquire(timeout=8):
                service.operations.release()
    finally:
        if address.is_socket():
            address.unlink()
        os.close(fd)


if __name__=='__main__':
    os.umask(0o077)
    if os.geteuid()==0 or not os.isatty(0) or not os.environ.get('SSH_TTY'):
        sys.exit('Start from an unprivileged SSH connection with a TTY.')
    try:
        runtime=Path('/run/user')/str(os.getuid())
        with open('/dev/tty','w',buffering=1) as control:
            session(runtime,Path.home()/'.local/share/qwen-workspaces',control)
    except (projects.ProjectError,RuntimeError,OSError):
        sys.exit('Workspace helper could not start. Check the private runtime, storage and existing SSH connections.')
