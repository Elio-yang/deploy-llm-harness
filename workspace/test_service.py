"""Offline checks with a temporary Unix socket and empty synthetic projects."""
import base64
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parent))
import server
import projects
import sandbox


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = projects.Projects(self.root / 'store')
        self.code = secrets.token_urlsafe(18)
        self.address = self.root / 'private.sock'
        self.s = server.Service(self.address, self.store, self.code)
        self.thread = threading.Thread(target=lambda:self.s.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()
        self.chat = str(uuid4())
        self.token = ''
        self.token = self.post('/login', {'code':self.code})['token']
        self.post('/create', {'chat':self.chat})

    def tearDown(self):
        self.s.stop.set()
        self.s.shutdown()
        self.s.server_close()
        self.store.close()
        self.tmp.cleanup()

    def http(self, method, route, data=None, origin=server.ORIGIN, host=server.HOST):
        c = http.client.HTTPConnection(host)
        c.sock = socket.socket(socket.AF_UNIX)
        c.sock.settimeout(15)
        c.sock.connect(str(self.address))
        headers = {'Content-Type':'application/json', 'Origin':origin}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        try:
            c.request(method,route,None if data is None else json.dumps(data),headers)
            r=c.getresponse()
            raw=r.read()
            self.assertEqual(r.getheader('Cache-Control'),'no-store')
            if route!='/ready':self.assertIsNone(r.getheader('Access-Control-Allow-Origin'))
            self.assertIsNone(r.getheader('WWW-Authenticate'))
            return r.status,raw
        finally:
            c.close()

    def post(self,route,data,status=200,**kwargs):
        received,body=self.http('POST',route,data,**kwargs)
        self.assertEqual(received,status,route)
        return json.loads(body)

    def grant(self,mode='ask'):
        return self.post('/permission',dict(chat=self.chat,mode=mode))['grant']

    def act(self,token,name,**args):
        return dict(chat=self.chat,name=name,args=args,grant=token)

    def permit(self,action):
        return dict(action,approval=self.post('/authorize',action)['approval'])

    def test_host_origin_login_and_static_files(self):
        self.assertEqual(self.http('GET','/ready',origin=server.PARENT)[0],204)
        self.assertEqual(self.http('GET','/ready',origin='http://other.invalid')[0],403)
        self.assertEqual(self.http('GET','/',host='localhost:18084')[0],403)
        for name in ('/','/qwen.svg','/workspace.css','/workspace.js'):
            status,body=self.http('GET',name)
            self.assertEqual(status,200)
            self.assertNotIn(self.code.encode(),body)
            self.assertNotIn(self.token.encode(),body)
        self.assertEqual(self.http('GET','/server.py')[0],404)
        self.post('/login',{'code':'wrong'},403)
        self.post('/login',{'code':self.code},403,origin=server.PARENT)
        self.post('/files',{'chat':self.chat},403,origin=server.PARENT)
        self.token=''
        self.post('/files',{'chat':self.chat},403)
        self.post('/permission',{'chat':self.chat,'mode':'changes'},403)

    def test_one_time_bound_approvals(self):
        key = self.grant()
        a=self.act(key,'write_file',path='saved.py',content='test')
        self.post('/tool',a,403)
        permit = self.permit(a)
        for args in (dict(path='other',content='test'), dict(path='saved.py',content='different')):
            self.post('/tool',dict(permit,args=args),403)
        self.assertFalse(self.store.load(self.chat))
        permit = self.permit(a)
        self.post('/tool',dict(permit,chat=str(uuid4())),403)
        self.assertEqual(self.post('/tool',permit)['changed'],['saved.py'])
        self.post('/tool',permit,403)
        self.assertEqual(self.store.load(self.chat),{'saved.py':b'test'})
        action=self.act(key,'list_files')
        self.post('/tool',action,403)
        permit=self.permit(action)
        with patch('permissions.time.monotonic',return_value=time.monotonic()+60):
            self.post('/tool',permit,403)
        self.assertIn('saved.py',self.post('/tool',self.permit(action))['output'])

    def test_unauthorized_command_never_runs(self):
        key=self.grant('changes')
        action=self.act(key,'run_command',command='echo test')
        with patch('server.sandbox.run') as runner:
            self.post('/tool',action,403)
            permit=self.permit(action)
            self.post('/tool',dict(permit,args={'command':'echo different'}),403)
            self.post('/tool',permit,403)
            runner.assert_not_called()

    def test_read_only_and_revocation(self):
        key=self.grant('read')
        self.post('/tool',self.act(key,'list_files'))
        for name,args in [('write_file',{'path':'a','content':'b'}),('run_command',{'command':'pwd'}),
                          ('edit_file',{'path':'a','old_text':'a','new_text':'b'}),('delete',{})]:
            action=self.act(key,name,**args)
            self.post('/authorize',action,403)
            self.post('/tool',action,403)
        self.post('/permission',dict(chat=self.chat,mode='off',grant=key))
        self.post('/tool',self.act(key,'list_files'),403)
        key=self.grant('changes')
        self.post('/tool',self.act(key,'list_files'))
        permit=self.permit(self.act(key,'write_file',path='x',content='value'))
        self.grant('read')
        self.post('/tool',permit,403)
        self.assertFalse(self.store.load(self.chat))

    def test_exact_edits(self):
        key=self.grant('changes')
        self.store.commit(self.chat,{'f':b'hello\nabc\nabc\n'})
        def edit(old,replacement,status):
            action=self.act(key,'edit_file',path='f',old_text=old,new_text=replacement)
            return self.post('/tool',self.permit(action),status)
        self.assertEqual(edit('abc','new',400)['error'],'ambiguous')
        self.assertEqual(edit('absent','new',400)['error'],'no_match')
        self.assertEqual(edit('hello','hi',200)['changed'],['f'])
        self.assertEqual(self.store.load(self.chat),{'f':b'hi\nabc\nabc\n'})
        self.assertEqual(edit('hello','bad',400)['error'],'no_match')

    def test_file_actions_and_safe_paths(self):
        data=base64.b64encode(b'plain text').decode()
        for path in ('../a','/usr/bin/local','x/../wrong','a//b','x\\z',''):
            self.post('/put',dict(chat=self.chat,path=path,data=data),400)
        self.post('/put',dict(chat=self.chat,path='src/a',data=data))
        self.post('/rename',dict(chat=self.chat,path='src/a',to='b'))
        self.assertEqual(self.post('/get',dict(chat=self.chat,path='b'))['data'],data)
        self.post('/remove',dict(chat=self.chat,path='b'))
        self.post('/delete',{'chat':self.chat})
        self.assertFalse(self.post('/files',{'chat':self.chat})['exists'])

    def test_nonzero_exit_does_not_commit(self):
        key=self.grant('ask')
        self.store.commit(self.chat,{'old':b'unchanged'})
        action=self.act(key,'run_command',command='echo nope > old; exit 2')
        result=self.post('/tool',self.permit(action))
        self.assertEqual(result['exit_code'],2)
        self.assertTrue(result['rolled_back'])
        self.assertEqual(self.store.load(self.chat),{'old':b'unchanged'})

    def test_disconnect_during_job_cancels(self):
        key=self.grant('changes')
        permit=self.permit(self.act(key,'run_command',command='sleep 5'))
        started=threading.Event()
        def wait(files,command,cancelled):
            started.set()
            limit=time.monotonic()+5
            while time.monotonic()<limit:
                if cancelled():raise sandbox.SandboxError('cancelled')
                time.sleep(.025)
            return dict(files={'bad':b'bad'},exit_code=0,output='',truncated=False)
        with patch('server.sandbox.run',side_effect=wait):
            result=[]
            job=threading.Thread(target=lambda:result.append(self.http('POST','/tool',permit)[0]))
            job.start()
            self.assertTrue(started.wait(2))
            self.post('/permission',dict(chat=self.chat,mode='off',grant=key))
            job.join(2)
            self.assertEqual(result,[400])
            self.assertFalse(self.store.load(self.chat))


if __name__=='__main__':
    os.umask(0o077)
    unittest.main()
