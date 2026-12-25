"""Translate the research MCP namespace between Codex and llama.cpp b13368.

Only Responses requests for this invocation pass through this local bridge.
Tool execution and approval stay entirely in Codex.
"""

import http.client
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading

NS = "mcp__research"
PREFIX = NS + "__"
TOOLS = {"web_search", "paper_search", "lookup_doi"}


def flatten(request):
    functions = []
    for item in request.get("tools", []):
        if item.get("type") == "namespace" and item.get("name") == NS:
            for fn in item["tools"]:
                if fn.get("type") == "function" and fn.get("name") in TOOLS:
                    functions.append({**fn, "name": PREFIX + fn["name"]})
        else:
            functions.append(item)
    if "tools" in request:
        request["tools"] = functions
    # Codex replays the prior tool calls in the next input after a result.
    for item in request.get("input", []):
        if (isinstance(item, dict) and item.get("type") == "function_call"
                and item.get("namespace") == NS and item.get("name") in TOOLS):
            item.pop("namespace")
            item["name"] = PREFIX + item["name"]


def restore(event):
    output = event.get("response", event).get("output", [])
    for item in [event.get("item"), *output]:
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        name = item.get("name", "")
        if name.startswith(PREFIX) and name[len(PREFIX):] in TOOLS:
            item.update(namespace=NS, name=name[len(PREFIX):])


class Responses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if not secrets.compare_digest(auth.encode(), self.server.authorization):
            return self.send_error(401)
        if self.path not in {"/v1/responses", "/v1/responses/input_tokens"}:
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.headers.get("Transfer-Encoding") or not 0 < size <= 32 * 1024**2:
                return self.send_error(413)
            payload = json.loads(self.rfile.read(size))
            flatten(payload)
        except (ValueError, TypeError, KeyError, AttributeError):
            return self.send_error(400)

        # Do not forward any credentials, cookies or caller-selected destination.
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.upstream_port, timeout=600)
        started = False
        try:
            upstream.request("POST", self.path, json.dumps(payload), {"Content-Type": "application/json"})
            res = upstream.getresponse()
            content_type = res.headers.get_content_type()
            self.send_response(res.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Connection", "close")
            self.end_headers()
            started = True
            if content_type == "text/event-stream":
                for line in res:
                    if line.startswith(b"data:") and line[5:].lstrip().startswith(b"{"):
                        event = json.loads(line[5:])
                        restore(event)
                        line = b"data: " + json.dumps(event).encode() + b"\n"
                    self.wfile.write(line)
            elif content_type == "application/json" and res.status == 200:
                data = json.load(res)
                restore(data)
                self.wfile.write(json.dumps(data).encode())
            else:
                self.wfile.write(res.read())
        except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
            if not started:
                self.send_error(502)
        finally:
            upstream.close()


def main():
    key = secrets.token_urlsafe(32)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
        server.authorization = ("Bearer " + key).encode()
        server.upstream_port = int(sys.argv[1])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        cmd = ["codex", "--no-daemon",
               "-c", f'model_providers.local_qwen4.base_url="{url}"',
               "-c", 'model_providers.local_qwen4.env_key="QWEN_SESSION_KEY"',
               *sys.argv[2:]]
        try:
            return subprocess.call(cmd, env={**os.environ, "QWEN_SESSION_KEY": key})
        finally:
            server.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
