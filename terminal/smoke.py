"""Test the private socket directly without opening any TCP ports or reading user data."""
import base64
import getpass
import json
import http.client
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import subprocess
import tempfile
import time

import session


def check(base, port):
    home = base / "home"
    home.mkdir(mode=0o700)
    (home / ".bashrc").write_text("PS1='READY> '\n")
    endpoint = base / "qwen-terminal" / "terminal.sock"
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.environ["USER"] = getpass.getuser()
            signal.signal(signal.SIGHUP, session.shutdown)
            with open("/dev/tty", "w", buffering=1) as control:
                session.session(base, port, home, control)
        except Exception:
            os._exit(1)
        os._exit(0)

    def request(path="/", address=host, headers=None, method="GET"):
        conn = http.client.HTTPConnection(address)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(5)
        conn.sock.connect(str(endpoint))
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        content = response.read()
        conn.close()
        return response.status, response.headers, content

    def ws(headers, source):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(str(endpoint))
        attrs = {
            "Host": host, "Upgrade": "websocket", "Connection": "Upgrade",
            "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
            "Sec-WebSocket-Version": "13", "Sec-WebSocket-Protocol": "tty", **headers,
        }
        if source:
            attrs["Origin"] = source
        text = "GET /ws HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in attrs.items())
        s.sendall((text + "\r\n").encode())
        return s

    def send(s, payload):
        assert len(payload) < 126
        mask = os.urandom(4)
        masked = bytes(x ^ mask[i % 4] for i, x in enumerate(payload))
        s.sendall(bytes([0x82, 0x80 | len(payload)]) + mask + masked)

    def receive_until(s, marker):
        buf = b""
        while marker not in buf and len(buf) < 65536:
            fragment = s.recv(4096)
            if not fragment:
                break
            buf += fragment
        assert marker in buf
        return buf

    try:
        msg = b""
        until = time.monotonic() + 30
        while b"Press Enter" not in msg and time.monotonic() < until:
            if select.select([master], [], [], 0.3)[0]:
                msg += os.read(master, 1024)
        pwd = re.search(rb"Password  (\S+)", msg)[1]
        auth = {"Authorization": "Basic " + base64.b64encode(b"terminal:" + pwd).decode()}
        assert (endpoint.stat().st_mode & 0o777) == 0o600
        assert (endpoint.parent.stat().st_mode & 0o777) == 0o700
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        assert len(children) == 2
        listeners = subprocess.check_output(["ss", "-lntup"], text=True)
        for child in children:
            assert pwd not in Path(f"/proc/{child}/cmdline").read_bytes()
            assert pwd not in Path(f"/proc/{child}/environ").read_bytes()
            assert f"pid={child}," not in listeners
        chat = f"http://127.0.0.1:{session.CHAT_PORTS[port]}"
        status, headers, body = request()
        assert status == 200 and b"<html" in body.lower(), ("index", status)
        assert "WWW-Authenticate" not in headers and "Access-Control-Allow-Origin" not in headers
        csp = headers["Content-Security-Policy"]
        assert f"frame-ancestors {chat};" in csp
        assert "script-src 'self';" in csp
        assert f"connect-src 'self' ws://{host};" in csp
        for name in ("terminal.js", "terminal.css", "xterm.css", "xterm.js", "addon-fit.js", "qwen.svg"):
            status, headers, body = request("/" + name)
            assert status == 200 and body, name
            assert "WWW-Authenticate" not in headers
            assert "Access-Control-Allow-Origin" not in headers
        assert request("/session.py")[0] == 403
        assert request("/token")[0] == 403
        assert request("/session")[0] == 403
        assert request("/ready")[0] == 403
        assert request(address="example.invalid")[0] == 403
        assert request(address="127.0.0.1:19999")[0] == 403
        status, headers, _ = request("/ready", headers={"Origin": chat})
        assert status == 204 and headers["Access-Control-Allow-Origin"] == chat
        assert "Access-Control-Allow-Credentials" not in headers
        assert "WWW-Authenticate" not in headers
        assert headers["Cache-Control"] == "no-store"
        assert request("/ready", headers={"Origin": origin})[0] == 403
        assert request("/ready", headers={"Origin": "https://example.invalid"})[0] == 403
        wrong = {"Authorization": "Basic dGVybWluYWw6d3Jvbmc="}
        for hdr in (auth, {"Origin": origin}, {**auth, "Origin": chat},
                    {**auth, "Origin": "https://example.invalid"}, {**wrong, "Origin": origin}):
            status, headers, body = request("/session", headers=hdr, method="POST")
            assert status == 403 and b'"token"' not in body, ("invalid login", status)
            assert "WWW-Authenticate" not in headers and "Access-Control-Allow-Origin" not in headers
        status, headers, body = request("/session", headers={**auth, "Origin": origin}, method="POST")
        assert status == 200 and headers["Content-Type"].startswith("application/json")
        assert "Set-Cookie" not in headers and "WWW-Authenticate" not in headers
        assert "Access-Control-Allow-Origin" not in headers and headers["Cache-Control"] == "no-store"
        token = json.loads(body)["token"]
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
        for child in children:
            assert token.encode() not in Path(f"/proc/{child}/cmdline").read_bytes()
            assert token.encode() not in Path(f"/proc/{child}/environ").read_bytes()
        for file in base.rglob("*"):
            if file.is_file():
                content = file.read_bytes()
                assert pwd not in content and token.encode() not in content
        protocol = {"Sec-WebSocket-Protocol": f"tty, session.{token}"}
        for hdr, src in [({}, origin), (auth, origin), (protocol, chat),
                         ({"Sec-WebSocket-Protocol": "tty, session.wrong"}, origin),
                         (protocol, "http://example.invalid"), (protocol, None)]:
            with ws(hdr, src) as stream:
                response = receive_until(stream, b"\r\n\r\n")
                assert b" 403 " in response and b"www-authenticate" not in response.lower()
        print("PASS: private sockets, no network listeners, static UI, CORS, CSP and session controls")
        with ws(protocol, origin) as stream:
            response = receive_until(stream, b"\r\n\r\n")
            assert b" 101 " in response and b"sec-websocket-protocol: tty\r\n" in response.lower()
            assert token.encode() not in response
            send(stream, b'{"AuthToken":"","columns":80,"rows":24}')
            receive_until(stream, b"READY> ")
            send(stream, b"0pwd; echo TERMINAL-$((8+1))\r")
            output = receive_until(stream, b"TERMINAL-9")
            assert str(home / "qwen-work").encode() in output
            send(stream, b"0exit\r")
        print("PASS: authenticated terminal ran pwd, echo and exit in a disposable home")
    finally:
        os.close(master)
        for _ in range(120):
            if os.waitpid(pid, os.WNOHANG)[0]:
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGTERM)
            os.waitpid(pid, 0)
            raise RuntimeError("SSH hangup did not stop the terminal")
    assert not endpoint.exists() and not endpoint.with_name("backend.sock").exists()
    print("PASS: closing the controlling terminal removed both sockets")


if __name__ == "__main__":
    if os.geteuid() == 0 or not __debug__:
        raise SystemExit("Use normal, unprivileged Python without -O.")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="qterm-verify-") as tmp:
        check(Path(tmp), session.PORTS[session.platform.machine()])
