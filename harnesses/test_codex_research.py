"""Offline regression checks for the local Responses adapter."""

import copy
import http.client
import http.server
import json
import threading
import unittest
from contextlib import contextmanager

from codex_research import NS, TOOLS, Responses, flatten, restore


@contextmanager
def serve(handler):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class Upstream(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.request_headers = self.headers
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        call = body["input"][0]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in [
            {"type": "response.output_item.added", "item": call},
            {"type": "response.output_item.done", "item": call},
            {"type": "response.completed", "response": {"output": [call]}},
        ]:
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class ResearchBridgeTest(unittest.TestCase):
    def test_only_known_research_tools(self):
        built_in = {"type": "function", "name": "exec_command"}
        other = {"type": "namespace", "name": "other", "tools": []}
        tools = [{"type": "function", "name": name} for name in sorted(TOOLS | {"unknown"})]
        request = {"tools": [built_in, {"type": "namespace", "name": NS, "tools": tools}, other]}
        flatten(request)
        self.assertEqual(request["tools"][0], built_in)
        self.assertEqual(request["tools"][-1], other)
        self.assertEqual({f["name"] for f in request["tools"][1:-1]},
                         {NS + "__" + name for name in TOOLS})

    def test_replay_preserves_ids_arguments_and_user_data(self):
        for tool in TOOLS:
            call = {"type": "function_call", "call_id": "id", "namespace": NS, "name": tool,
                    "arguments": '{"query":"mcp__research__lookup_doi"}'}
            expected = copy.deepcopy(call)
            payload = {"input": [call]}
            flatten(payload)
            self.assertEqual(call["name"], NS + "__" + tool)
            self.assertNotIn("namespace", call)
            restore({"output": payload["input"]})
            self.assertEqual(call, expected)

    def test_local_auth_and_stream(self):
        with serve(Upstream) as upstream, serve(Responses) as bridge:
            bridge.upstream_port = upstream.server_port
            bridge.authorization = b"Bearer synthetic"
            conn = http.client.HTTPConnection("127.0.0.1", bridge.server_port, timeout=5)
            conn.request("POST", "/v1/responses", "{}")
            denied = conn.getresponse()
            self.assertEqual(denied.status, 401)
            denied.read()
            self.assertFalse(hasattr(upstream, "request_headers"))
            item = {"type": "function_call", "name": "web_search", "namespace": NS}
            conn.request("POST", "/v1/responses", json.dumps({"input": [item]}),
                         {"Authorization": "Bearer synthetic", "Cookie": "do-not-forward"})
            response = conn.getresponse()
            lines = [line[6:] for line in response.read().splitlines() if line.startswith(b"data: ")]
            conn.close()
            self.assertNotIn("Authorization", upstream.request_headers)
            self.assertNotIn("Cookie", upstream.request_headers)
            self.assertEqual(lines[-1], b"[DONE]")
            self.assertEqual(json.loads(lines[0])["item"], item)
            self.assertEqual(json.loads(lines[1])["item"], item)
            self.assertEqual(json.loads(lines[2])["response"]["output"], [item])


if __name__ == "__main__":
    unittest.main()
