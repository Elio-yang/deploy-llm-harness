#!/usr/bin/python3
"""Offline checks. Uses a real sandboxed OpenCode binary with synthetic model and tool callbacks."""
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_adapter as oc


def call(name, args, number=1):
    return {'id': f'call_{number}', 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(args)}}


def message(**fields):
    return {'choices': [{'message': {'role': 'assistant', **fields}}]}


class Adapter(unittest.TestCase):
    def reject(self, code, fn, *args, **kwargs):
        with self.assertRaises(oc.AdapterError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def check_payload(self, request, allowed, effort='xhigh'):
        self.assertEqual(request['model'], oc.MODEL)
        self.assertFalse(request['stream'])
        self.assertEqual(request['reasoning_effort'], effort)
        self.assertEqual(request['chat_template_kwargs']['enable_thinking'], effort != 'off')
        tools = request['tools']
        self.assertEqual(len(tools), len(allowed))
        self.assertEqual({t['function']['name'] for t in tools}, {'workspace_' + n for n in allowed})
        self.assertNotIn(str(oc.HERE), json.dumps(request))
        for tool in tools:
            fn = tool['function']
            keys = oc.TOOLS[fn['name'].removeprefix('workspace_')][1]
            self.assertEqual(set(fn['parameters'].get('properties', {})), set(keys))

    def test_real_agent_with_five_mocked_tools(self):
        actions = [('list_files', {}), ('read_file', {'path': 'example.txt'}),
                   ('edit_file', {'path': 'example.txt', 'old_text': 'before', 'new_text': 'after'}),
                   ('write_file', {'path': 'another.txt', 'content': 'quoted "text"\n雪'}),
                   ('run_command', {'command': 'echo example'})]
        invocations, steps, messages = [], [], []
        prompt = 'Test workspace with synthetic data only.'

        def tool(name, args):
            # No file I/O or command execution.
            self.assertEqual((name, args), actions[len(invocations)])
            invocations.append((name, args))
            return {'output': 'mocked-' + name, 'truncated': False}

        def complete(request):
            self.check_payload(request, oc.TOOLS)
            history = request['messages']
            self.assertEqual([m['content'] for m in history if m['role'] == 'user'], [prompt])
            n = len(invocations)
            self.assertEqual(len(messages), n)
            messages.append(history)
            if n:
                previous = history[-1]
                self.assertEqual(previous['role'], 'tool')
                self.assertEqual(previous['tool_call_id'], f'call_{n}')
                self.assertEqual(json.loads(previous['content'])['output'], 'mocked-' + invocations[-1][0])
            if n < len(actions):
                name, args = actions[n]
                return message(tool_calls=[call('workspace_' + name, args, n + 1)])
            return message(content='Synthetic completion.')

        result = oc.run(prompt, tool, completion=complete, timeout=60,
                        event=lambda kind, data: steps.append((kind, data['number'])))
        self.assertEqual(result, 'Synthetic completion.')
        self.assertEqual(invocations, actions)
        self.assertEqual(steps, [('step', n) for n in range(1, len(actions) + 2)])

    def test_real_agent_readonly_broker_denial(self):
        allowed = frozenset(('list_files', 'read_file'))
        denied = []

        def tool(name, args):
            denied.append((name, args))
            return {'error': 'denied'}

        def complete(request):
            self.check_payload(request, allowed, 'off')
            if not denied:
                return message(tool_calls=[call('workspace_read_file', {'path': 'missing.txt'})])
            self.assertEqual(json.loads(request['messages'][-1]['content']), {'error': 'denied'})
            return message(content='Access denied.')

        result = oc.run('Read the example.', tool, allowed_tools=allowed, effort='off', completion=complete)
        self.assertEqual(result, 'Access denied.')
        self.assertEqual(denied, [('read_file', {'path': 'missing.txt'})])

    def test_forbidden_call_never_reaches_agent_or_broker(self):
        def complete(request):
            self.check_payload(request, ['list_files'])
            return message(tool_calls=[call('workspace_write_file', {'path': 'x', 'content': 'sample'})])
        self.reject('tool_denied', oc.run, 'List files.', self.fail, allowed_tools=['list_files'],
                    completion=complete)

    def test_no_native_tools_or_invalid_arguments(self):
        self.reject('tool_denied', oc._payload,
                    {'model': oc.MODEL, 'stream': True, 'tools': [{'function': {'name': 'bash'}}]},
                    set(oc.TOOLS), 'high')
        for name, args in [('bash', {'command': 'echo example'}),
                           ('workspace_read_file', {'path': '/../secret'}),
                           ('workspace_read_file', {'path': 'x', 'chat': 'other'}),
                           ('workspace_write_file', {'path': 'x', 'content': 1}),
                           ('workspace_run_command', {'command': ''}),
                           ('workspace_run_command', {'command': 'a\0b'}),
                           ('workspace_edit_file', {'path': 'x', 'old_text': '', 'new_text': 'a'})]:
            self.reject('tool_denied', oc._reply, message(tool_calls=[call(name, args)]), oc.TOOLS, [])

    def test_no_fallback_and_validation(self):
        with patch.object(oc.subprocess, 'Popen', side_effect=FileNotFoundError) as launch:
            for kw in ({'allowed_tools': []}, {'allowed_tools': ['unknown']}, {'timeout': 0},
                       {'effort': 'medium'}):
                self.reject('invalid_request', oc.run, 'Test', self.fail, completion=self.fail, **kw)
            self.reject('cancelled', oc.run, 'Test', self.fail, completion=self.fail, cancelled=lambda: True)
            launch.assert_not_called()
            self.reject('adapter_unavailable', oc.run, 'synthetic prompt', self.fail, completion=self.fail)
            args, kwargs = launch.call_args
            self.assertNotIn('synthetic prompt', repr(args) + repr(kwargs))
            self.assertEqual(launch.call_count, 1)

    def test_timeout(self):
        self.reject('timeout', oc.run, 'Test.', self.fail, timeout=.04, completion=self.fail)

    def test_call_budget_and_cancel_before_dispatch(self):
        def respond(payload):
            return message(tool_calls=[call('workspace_list_files', {}, i)
                                       for i in range(oc.MAX_CALLS + 1)])
        self.reject('quota', oc.run, 'Test.', self.fail, completion=respond)
        stop = threading.Event()

        def interrupt(payload):
            stop.set()
            return message(tool_calls=[call('workspace_list_files', {})])
        self.reject('cancelled', oc.run, 'Test.', self.fail,
                    completion=interrupt, cancelled=stop.is_set)

    def test_unexpected_mcp_call_never_executes(self):
        allowed = {'list_files', 'read_file'}
        payload = {'model': oc.MODEL, 'stream': True, 'messages': [],
                   'tools': [{'function': {'name': 'workspace_' + key}} for key in allowed]}
        for call_args in ({'path': 'different.txt'}, {'path': '../bad'}):
            with patch.object(oc, '_Exchange') as channel:
                channel.return_value.read.side_effect = [
                    {'type': 'model', 'data': payload},
                    {'type': 'tool', 'data': {'name': 'read_file', 'args': call_args}}
                ]
                self.reject('tool_denied', oc._run, None, lambda: None, 'Test', allowed, 'high',
                            self.fail, None, lambda _: message(tool_calls=[
                                call('workspace_read_file', {'path': 'approved.txt'})]))

    def test_http_boundary_without_network(self):
        response = message(content='Mocked')
        with patch.object(oc.http.client, 'HTTPConnection') as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = json.dumps(response).encode()
            self.assertEqual(oc._infer({'model': oc.MODEL}, lambda: None), response)
            self.assertEqual(factory.call_args.args, ('127.0.0.1', 8080))
            self.assertEqual(conn.request.call_args.args[:2], ('POST', '/v1/chat/completions'))
            conn.getresponse.return_value.status = 403
            self.reject('model_failed', oc._infer, {'model': oc.MODEL}, lambda: None)


if __name__ == '__main__':
    unittest.main()
