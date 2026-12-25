"""Ephemeral, per-chat grants. Only the SSH-authenticated portal can issue them."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import secrets
from threading import Event, Lock
import time

READ = frozenset(('list_files','read_file'))
CHANGE = frozenset(('write_file','edit_file','run_command'))
MODES = ('ask','read','changes')


class Denied(Exception):
    def __init__(self, code='denied'):
        super().__init__(code)
        self.code=code


@dataclass
class Grant:
    chat: str
    mode: str
    engine: str = 'native'
    revoked: Event = field(default_factory=Event)
    pending: tuple | None = None


def fingerprint(data):
    # The authorization covers every argument, including whitespace, the path
    # and the complete replacement. Never persist a pending command body.
    body = json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(',',':'), allow_nan=False)
    return hashlib.sha256(body.encode('ascii')).digest()


class Permissions:
    def __init__(self):
        self.lock = Lock()
        self.grants = {}

    def change(self, request):
        name = request.get('mode')
        chat = request['chat']
        with self.lock:
            if name == 'off':
                if set(request) != {'chat','mode','grant'}:
                    raise Denied()
                grant = self._find(request)
                grant.revoked.set()
                del self.grants[request['grant']]
                return {'connected':False}
            engine = request.get('engine','native')
            if (set(request) not in ({'chat','mode'},{'chat','mode','engine'})
                    or name not in MODES or engine not in ('native','opencode')):
                raise Denied()
            self._revoke(chat)
            token = secrets.token_urlsafe(32)
            self.grants[token] = Grant(chat, name, engine)
            return {'grant':token}

    def _revoke(self,chat):
        for token,item in list(self.grants.items()):
            if item.chat == chat:
                item.revoked.set()
                del self.grants[token]

    def drop(self,chat):
        with self.lock:
            self._revoke(chat)

    def _find(self, data):
        key = data.get('grant')
        if not isinstance(key,str):
            raise Denied()
        grant = self.grants.get(key)
        if not grant or grant.chat != data.get('chat') or grant.revoked.is_set():
            raise Denied('expired')
        return grant

    def require_agent(self, data):
        with self.lock:
            grant = self._find(data)
            if grant.engine != 'opencode':
                raise Denied()
            return grant

    def check(self, data, *, issue=False):
        # A grant is independent of the login token and valid for just one
        # project. Even a command that looks read-only requires execution rights.
        with self.lock:
            grant = self._find(data)
            args = {k:data[k] for k in ('chat','name','args') if k in data}
            if set(args) != {'chat','name','args'} or not isinstance(args['args'],dict):
                raise Denied()
            name=args['name']
            if not isinstance(name,str) or name not in (READ | CHANGE):
                raise Denied()
            if grant.mode=='read' and name not in READ:
                raise Denied()
            required = grant.mode=='ask' or name in CHANGE
            if issue:
                if not required or set(data)!= {'chat','name','args','grant'}:
                    raise Denied()
                approval=secrets.token_urlsafe(32)
                grant.pending=(approval,fingerprint(args),time.monotonic()+45)
                return {'approval':approval}
            if required:
                prior=grant.pending
                grant.pending=None
                nonce=data.get('approval')
                if (not prior or not isinstance(nonce,str)
                        or set(data)!={'chat','name','args','grant','approval'}
                        or time.monotonic()>prior[2]
                        or not hmac.compare_digest(prior[0].encode(),nonce.encode())
                        or not hmac.compare_digest(prior[1],fingerprint(args))):
                    raise Denied('approval_required')
            elif set(data)!={'chat','name','args','grant'}:
                raise Denied()
            return grant, args
