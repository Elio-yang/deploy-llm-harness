"""Offline boundary tests. Only socket pairs are used, never an external host."""
import http.client
import json
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import worker

SITE = 'http://127.0.0.1:18080'
URL = 'https://example.org/page'


class Boundary(unittest.TestCase):
    def send(self, path, data=None, host=server.HOST, origin=SITE, method='POST', extra=None):
        a, b = socket.socketpair()
        a.settimeout(3)
        b.settimeout(3)
        def handle():
            with b:
                server.Gateway(b, ('127.0.0.1', 1), None)
        task = threading.Thread(target=handle)
        task.start()
        with a:
            conn = http.client.HTTPConnection(host)
            conn.sock = a
            headers = {'Origin': origin, 'Content-Type': 'application/json', 'X-Qwen-Reader': '1'}
            headers.update(extra or {})
            conn.request(method, path, json.dumps(data), headers)
            response = conn.getresponse()
            raw = response.read()
            task.join(2)
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            return response.status, response.headers, json.loads(raw) if raw else {}

    def test_origin_and_paths(self):
        for site in server.ORIGINS:
            status, headers, body = self.send('/ready', method='GET', origin=site)
            self.assertEqual((status, body.get('reader')), (200, 1))
            self.assertEqual(headers.get('Access-Control-Allow-Origin'), site)
        self.assertEqual(self.send('/search', method='OPTIONS')[0], 204)
        with patch('server.worker') as delegate:
            for site in ('null', 'https://example.org', 'http://127.0.0.1:18081', SITE + '.example.org'):
                status, headers, _ = self.send('/read', origin=site)
                self.assertEqual(status, 403)
                self.assertNotIn('Access-Control-Allow-Origin', headers)
            self.assertEqual(self.send('/ready', host='example.org', method='GET')[0], 403)
            self.assertEqual(self.send('/read?url=x')[0], 403)
            self.assertEqual(self.send('/read', extra={'X-Qwen-Reader':'0'})[0], 400)
            self.assertEqual(self.send('/read', 'a'*30000)[0], 413)
            delegate.assert_not_called()

    def test_only_issued_sources(self):
        with patch('server.worker', return_value={'provider':'Example', 'results':[
                {'title':'One', 'url':URL, 'candidates':[URL]}]}):
            status, _, data = self.send('/search', dict(kind='web', query='sample', sites=['example.org']))
        self.assertEqual(status, 200)
        rec = data['results'][0]
        self.assertNotIn('candidates',rec)
        ticket = rec['ticket']
        with patch('server.worker', return_value={'status':'read'}) as delegate:
            self.assertEqual(self.send('/read', dict(ticket=ticket,focus='x'))[2]['status'],'read')
            self.assertEqual(delegate.call_args.args[2]['sites'], ['example.org'])
            self.assertEqual(delegate.call_args.args[2]['candidates'], [URL])
            delegate.reset_mock()
            for invalid in ({'url':URL},{'ticket':ticket,'focus':'x','url':URL},
                            {'ticket':ticket,'focus':'x','sites':[]},
                            {'ticket':ticket[:-2]+'@@','focus':'x'},{'ticket':URL,'focus':'x'}):
                self.assertEqual(self.send('/read',invalid)[0], 400)
            with patch('server.time.time',return_value=time.time()+server.LIFETIME+5):
                self.assertEqual(self.send('/read',dict(ticket=ticket,focus='x'))[0], 400)
            delegate.assert_not_called()

    def test_no_search_on_bad_input(self):
        with patch('server.worker') as fn:
            for data in ([], {}, dict(kind='url',query='hello',sites=[]), dict(kind='paper',query='x',sites=['example.org'])):
                self.assertEqual(self.send('/search',data)[0],400)
            fn.assert_not_called()

    def test_redirect_policy_and_pdf_hint(self):
        import transport
        src=b'<meta name="citation_pdf_url" content="https://outside.org/doc.pdf"><p>Abstract</p>'
        with patch('transport.get_document', return_value=(URL,'html',src)) as fetch:
            result=worker.read(dict(kind='web',sites=['example.org'],candidates=[URL],focus='test'))
            self.assertEqual(fetch.call_count,1)
            self.assertNotEqual(result.get('url'),'https://outside.org/doc.pdf')

    def test_public_error_only(self):
        with patch('server.worker',side_effect=RuntimeError('private-debug-marker')):
            status,_,data=self.send('/search',dict(kind='web',query='hello',sites=[]))
        self.assertEqual((status,data),(502,{'error':'unavailable'}))


if __name__=='__main__':
    unittest.main()
