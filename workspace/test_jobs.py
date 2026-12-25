"""Test only the in-memory handoff. No shell commands, inference or real projects."""
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs
import permissions


class FakeError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__('not for clients')


class Tests(unittest.TestCase):
    def setUp(self):
        self.stop = Event()
        self.jobs = jobs.Jobs(self.stop)
        self.chat = str(uuid4())
        self.id = str(uuid4())
        self.grant = permissions.Grant(self.chat, 'ask')
        self.grant.engine = 'opencode'
        self.fake = SimpleNamespace(run=None, AdapterError=FakeError)
        mocked = patch.dict(sys.modules, opencode_adapter=self.fake)
        mocked.start()
        self.addCleanup(mocked.stop)

    def tearDown(self):
        self.stop.set()
        worker = self.jobs.worker
        if worker:
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive(), 'Run failed to exit')

    def send(self, action='poll', grant=None, **fields):
        request = dict(chat=self.chat, grant='temporary-token', run=self.id, action=action)
        request.update(fields)
        return self.jobs.step(request, grant or self.grant)

    def start(self, fake, **kwargs):
        self.fake.run = fake
        request = dict(prompt='Synthetic prompt', **kwargs)
        self.assertEqual(self.send('start', **request), {'waiting': True})

    def wait(self):
        until = time.monotonic() + 2
        while time.monotonic() < until:
            reply = self.send()
            if 'waiting' not in reply:
                return reply
            time.sleep(.005)
        self.fail('Polling never returned a call or completion')

    def test_rendezvous(self):
        seen = []

        def run(prompt, tool, **kwargs):
            seen.append((prompt, kwargs['effort'], kwargs['allowed_tools']))
            seen.append(tool('list_files', {}))
            seen.append(tool('run_command', {'command': 'test'}))
            return 'Final reply'

        self.start(run, effort='high')
        proposal = self.wait()
        call = proposal['call']
        self.assertEqual(call['name'], 'list_files')
        self.assertEqual(call['args'], {})
        self.assertEqual(self.send(), proposal)
        self.assertEqual(seen, [('Synthetic prompt', 'high', permissions.READ | permissions.CHANGE)])
        self.assertNotIn('temporary-token', str(call))
        self.assertEqual(self.send('reply', call=call['id'], result={'output':'a'}),
                         {'waiting':True})
        reply = self.wait()
        command = reply['call']
        self.assertNotEqual(call['id'], command['id'])
        self.assertEqual(command['name'], 'run_command')
        self.assertEqual(command['args'], {'command': 'test'})
        self.assertEqual(self.send('reply', call=call['id'], result={'output':'second'}),
                         {'error': 'invalid_call'})
        command['args']['command'] = 'replacement'
        self.assertEqual(self.send()['call']['args']['command'],'test')
        self.send('reply', call=command['id'], result={'error':'denied'})
        self.assertEqual(self.wait(), {'answer':'Final reply'})
        self.assertEqual(seen[1:], [{'output':'a'}, {'error':'denied'}])
        self.assertEqual(self.send(), {'error':'expired'})
        self.assertEqual(self.send('start', prompt='repeat'), {'error':'expired'})

    def test_denial_prevents_additional_proposals(self):
        seen = []
        def run(prompt, tool, **kwargs):
            seen.append(tool('write_file', {'path': 'code.py', 'content': 'example'}))
            seen.append(tool('run_command', {'command': 'test'}))
            return 'Stopped editing'
        self.start(run)
        call = self.wait()['call']
        self.send('reply', call=call['id'], result={'error': 'denied'})
        self.assertEqual(self.wait(), {'answer': 'Stopped editing'})
        self.assertEqual(seen, [{'error': 'denied'}, {'error': 'denied'}])

    def test_matching_grant_and_run(self):
        def run(prompt, tool, **kwargs):
            tool('read_file', {'path':'a/b'})
            return 'Done'
        self.start(run)
        call = self.wait()['call']
        other = permissions.Grant(self.chat, 'ask')
        other.engine = 'opencode'
        for options, expected in [({'grant':other}, 'expired'), ({'chat':str(uuid4())}, 'denied'),
                                  ({'run':str(uuid4())}, 'expired')]:
            self.assertEqual(self.send('reply', call=call['id'], result={'output':'invalid'}, **options),
                             {'error':expected})
        self.assertEqual(self.send('reply', call=str(uuid4()), result={'output':'invalid'}),
                         {'error':'invalid_call'})
        self.assertEqual(self.send('start', run=str(uuid4()), prompt='other'), {'error':'busy'})
        self.assertEqual(self.send('cancel', run=str(uuid4())), {'error':'expired'})
        self.assertEqual(self.send()['call'], call)
        self.assertEqual(self.send('cancel'), {'cancelled':True})
        self.jobs.worker.join(timeout=2)
        self.assertEqual(self.send('reply', call=call['id'], result={'output':'late'}), {'error':'expired'})

    def test_callback_errors(self):
        seen = []
        def run(prompt, tool, **kwargs):
            for name, args in [
                ('system_shell',{}), ('read_file',{'path':'../outside'}),
                ('read_file',{'path':'/file'}), ('edit_file',{'path':'x','new_text':'n','old_text':''}),
                ('write_file',{'path':'x','content':'a'*262145}),
                ('run_command',{'command':'          '}),
                ('run_command',{'command':'a\rhidden'}), ('run_command',{'command':'a\u202ehidden'}),
                ('list_files',{'extra':True}),
            ]:
                seen.append(tool(name, args))
            return 'Done'
        self.start(run)
        self.assertEqual(self.wait(), {'answer':'Done'})
        self.assertEqual(seen[0], {'error':'denied'})
        self.assertEqual(seen[1:], [{'error':'invalid_arguments'}]*8)

    def test_bad_payloads(self):
        for value in ('',None,'\0','\udc00',' '*50,'x'*(jobs.MAX_PROMPT+1)):
            self.assertEqual(self.send('start', prompt=value), {'error':'invalid_request'})
        for action, fields in [('start',{'prompt':'abc','effort':'maximum'}),
                               ('start',{'prompt':'abc','messages':[]}),
                               ('poll',{'run':'not-an-id'}), ('poll',{'chat':'../abc'}),
                               ('poll',{'extra':True}), ('cancel',{'answer':'not allowed'}),
                               ('reply',{}), ('other',{})]:
            self.assertEqual(self.send(action, **fields), {'error':'invalid_request'})
        self.grant.engine='native'
        self.assertEqual(self.send('start', prompt='abc'), {'error':'denied'})
        self.assertIsNone(self.jobs.worker)

    def test_bad_result_cannot_consume_proposal(self):
        seen=[]
        def run(prompt, tool, **kwargs):
            seen.append(tool('edit_file', {'path':'code.py','old_text':'ABC','new_text':'DEF'}))
            return 'Done'
        self.start(run)
        call = self.wait()['call']
        for result in [[],{}, {'error':'secret token'}, {'output':'','approval':'secret'},
                       {'output':'','exit_code':True}, {'output':'','truncated':'abc'},
                       {'output':'x','changed':['../secret']}, {'output':'x'*262145}]:
            self.assertEqual(self.send('reply',call=call['id'],result=result), {'error':'invalid_request'})
        self.assertEqual(self.send()['call'],call)
        reply = {'output':'ok','changed':['code.py'],'exit_code':0,'truncated':False}
        self.send('reply',call=call['id'],result=reply)
        self.assertEqual(self.wait(),{'answer':'Done'})
        self.assertEqual(seen,[reply])

    def test_read_only(self):
        taken = []
        self.grant.mode = 'read'
        def run(prompt, tool, **kwargs):
            taken.append(kwargs['allowed_tools'])
            taken.append(tool('write_file',{'path':'x','content':'y'}))
            taken.append(tool('run_command',{'command':'test'}))
            taken.append(tool('read_file',{'path':'a/b'}))
            return 'Done'
        self.start(run)
        call = self.wait()['call']
        self.assertEqual(call['name'],'read_file')
        self.send('reply',call=call['id'],result={'output':'ok'})
        self.assertEqual(self.wait(),{'answer':'Done'})
        self.assertEqual(taken,[permissions.READ,{'error':'denied'},{'error':'denied'},{'output':'ok'}])

    def test_quota(self):
        def run(prompt, tool, **kwargs):
            for i in range(13):
                tool('list_files',{})
            return 'No more calls'
        self.start(run)
        for i in range(12):
            call=self.wait()['call']
            self.send('reply',call=call['id'],result={'output':'ok'})
        self.assertEqual(self.wait(),{'error':'quota'})

    def test_revocation(self):
        seen = []
        def run(prompt, tool, **kwargs):
            seen.append(tool('list_files',{}))
            return 'Never deliver'
        self.start(run)
        self.wait()
        self.grant.revoked.set()
        self.jobs.worker.join(timeout=2)
        self.assertEqual(seen,[{'error':'cancelled'}])
        self.assertEqual(self.send(),{'error':'expired'})

    def test_shutdown(self):
        done = Event()
        started = Event()
        def run(prompt, tool, cancelled, **kwargs):
            started.set()
            while not cancelled():
                time.sleep(.005)
            done.set()
            return 'Never deliver'
        self.start(run)
        self.assertTrue(started.wait(timeout=1))
        self.stop.set()
        self.assertTrue(done.wait(timeout=1))
        self.assertEqual(self.send(),{'error':'expired'})

    def test_inactivity_and_deadline(self):
        def run(prompt, tool, **kwargs):
            tool('list_files',{})
            return 'Late'
        self.start(run)
        self.wait()
        with self.jobs.cv:
            self.jobs.current.last -= jobs.IDLE_SECONDS + 1
            self.jobs.cv.notify_all()
        self.jobs.worker.join(timeout=2)
        self.assertFalse(self.jobs.worker.is_alive())
        self.assertEqual(self.send(),{'error':'expired'})
        self.id=str(uuid4())
        self.start(run)
        self.wait()
        with self.jobs.cv:
            self.jobs.current.deadline = time.monotonic() - 1
            self.jobs.cv.notify_all()
        self.assertEqual(self.wait(),{'error':'timeout'})

    def test_real_approval_boundary(self):
        # Reuse the Unix-only HTTP fixture with a disposable project.
        import test_service
        web = test_service.ServiceTest()
        web.setUp()
        self.addCleanup(web.tearDown)
        seen = []

        def run(prompt, tool, **kwargs):
            seen.append(tool('write_file', {'path': 'note.txt', 'content': 'hello'}))
            return 'Saved synthetic file'
        self.fake.run = run
        native = web.grant()
        start = dict(chat=web.chat, grant=native, run=self.id, action='start',
                     prompt='Synthetic fixture', effort='off')
        web.post('/agent', start, 403)
        grant = web.post('/permission', dict(chat=web.chat, mode='ask', engine='opencode'))['grant']
        base = dict(chat=web.chat, run=self.id, grant=grant)
        self.assertEqual(web.post('/agent', dict(start, grant=grant)), {'waiting': True})

        def poll():
            until = time.monotonic() + 2
            while time.monotonic() < until:
                response = web.post('/agent', dict(base, action='poll'))
                if not response.get('waiting'):
                    return response
                time.sleep(.005)
            self.fail('No response to proposal')
        proposal = poll()['call']
        self.assertEqual(proposal['name'], 'write_file')
        self.assertEqual(seen, [])
        action = web.act(grant, proposal['name'], **proposal['args'])
        web.post('/tool', action, 403)
        self.assertEqual(web.store.load(web.chat), {})
        result = web.post('/tool', web.permit(action))
        self.assertEqual(web.store.load(web.chat), {'note.txt': b'hello'})
        web.post('/agent', dict(base, action='reply', call=proposal['id'], result=result))
        self.assertEqual(poll(), {'answer': 'Saved synthetic file'})
        self.assertEqual(seen, [result])

    def test_exception_filter(self):
        for exc, code in [(FakeError('model_failed'),'model_failed'),
                          (FakeError('secret-token'),'adapter_failed'),
                          (RuntimeError('secret-token'),'adapter_failed')]:
            def run(prompt, tool, **kwargs):
                raise exc
            self.id = str(uuid4())
            self.start(run)
            self.assertEqual(self.wait(), {'error':code})


if __name__ == '__main__':
    unittest.main()
