"""One SSH session owns a private, authenticated ttyd terminal. Linux only."""
import fcntl
import os
from pathlib import Path
import platform
import secrets
import select
import signal
import stat
import subprocess as sp
import sys
import time


BIN = Path(__file__).resolve().parents[1] / "runtime/terminal" / platform.machine()
PORTS = {"aarch64": 18081, "x86_64": 18082}
WEB = Path(__file__).resolve().parent / "web"
CHAT_PORTS = {18081: 18080, 18082: 8080}


def private_dir(path):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError(f"Expected a private directory owned by this user: {path}")


def config(folder, port, hashed, token):
    # The random token stays in the gateway and authenticated browser memory.
    # Match the forwarded Host including its port so other origins cannot
    # use DNS rebinding to open a terminal. No TCP listener is created.
    host = f"127.0.0.1:{port}"
    chat = f"http://127.0.0.1:{CHAT_PORTS[port]}"
    return f"""
{{
    admin off
    auto_https off
    persist_config off
    servers {{
        protocols h1
    }}
}}
http://:{port} {{
    bind unix/{folder}/terminal.sock|0600
    @foreign not header Host {host}
    @ready {{
        method GET
        path /ready
        header Origin {chat}
    }}
    @login {{
        method POST
        path /session
        header Origin http://{host}
    }}
    @terminal {{
        method GET
        path /ws
        header Origin http://{host}
        header Upgrade websocket
        header_regexp Sec-WebSocket-Protocol `^tty, *session[.]{token}$`
    }}
    @assets {{
        method GET HEAD
        path / /index.html /terminal.js /terminal.css /xterm.css /xterm.js /addon-fit.js /qwen.svg /LICENSE-xterm.txt /LICENSE-addon-fit.txt /LICENSE-lobe-icons.txt
    }}
    route {{
        header {{
            Cache-Control "no-store"
            Content-Security-Policy "default-src 'none'; frame-ancestors {chat}; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' ws://{host}; img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'"
            Referrer-Policy "no-referrer"
            X-Content-Type-Options nosniff
        }}
        respond @foreign 403
        handle @ready {{
            header Access-Control-Allow-Origin {chat}
            respond 204
        }}
        handle @login {{
            basic_auth {{
                terminal {hashed}
            }}
            header Content-Type application/json
            respond `{{"token":"{token}"}}` 200
        }}
        handle @terminal {{
            reverse_proxy unix/{folder}/backend.sock {{
                header_up -Authorization
                header_up -Cookie
                header_up Sec-WebSocket-Protocol tty
                header_up X-Terminal-User terminal
            }}
        }}
        handle @assets {{
            root * "{WEB}"
            file_server
        }}
        respond 403
    }}
    handle_errors {{
        header -WWW-Authenticate
        header Cache-Control "no-store"
        respond 403
    }}
}}
""".encode()


def wait_socket(path, child):
    for _ in range(200):
        if child.poll() is not None:
            raise RuntimeError(f"{Path(child.args[0]).name} exited with {child.returncode}")
        if path.is_socket():
            os.chmod(path, 0o600)
            return
        time.sleep(0.05)
    raise RuntimeError(f"Timed out waiting for {path}")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait()


def session(runtime, port, home, control):
    private_dir(runtime)
    folder = runtime / "qwen-terminal"
    folder.mkdir(exist_ok=True, mode=0o700)
    private_dir(folder)
    frontend, backend = folder / "terminal.sock", folder / "backend.sock"
    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        raise RuntimeError("A terminal connection is already open under this account.") from None
    env = {
        "HOME": str(home), "USER": os.environ["USER"], "LANG": "C.UTF-8",
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HISTFILE": "/dev/null",
    }
    cwd = home / "qwen-work"
    cwd.mkdir(mode=0o700, exist_ok=True)
    options = dict(cwd=cwd, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    gateway_env = dict(env, XDG_DATA_HOME=str(folder), XDG_CONFIG_HOME=str(folder))
    children = []
    try:
        for path in (frontend, backend):
            if path.is_socket():
                path.unlink()
        password = secrets.token_urlsafe(18)
        hashed = sp.run([BIN / "caddy", "hash-password"], env=gateway_env, check=True,
                        input=password.encode(), stdout=sp.PIPE, stderr=sp.DEVNULL,
                        timeout=20).stdout.decode().strip()
        # ttyd -c would expose plaintext in the process list. Instead require
        # the identity header from the gateway after it checks the WebSocket token.
        children.append(sp.Popen([
            BIN / "ttyd", "-i", backend, "-H", "X-Terminal-User", "-O",
            "-W", "-m", "1", "-d", "0", "--", "/bin/bash", "-i",
        ], stdin=sp.DEVNULL, env=env, **options))
        wait_socket(backend, children[-1])
        children.append(sp.Popen([BIN / "caddy", "run", "--config", "-", "--adapter", "caddyfile"],
                                 stdin=sp.PIPE, env=gateway_env, **options))
        children[-1].stdin.write(config(folder, port, hashed, secrets.token_urlsafe(32)))
        children[-1].stdin.close()
        wait_socket(frontend, children[-1])
        control.write(f"\nOpen the chat Terminal panel or http://127.0.0.1:{port}/ and sign in.\n"
                      f"Username  terminal\nPassword  {password}\n"
                      "Keep this SSH window open. Press Enter or Ctrl+C here to stop.\n")
        control.flush()
        del password, hashed
        while not stopping:
            if any(child.poll() is not None for child in children):
                raise RuntimeError("A terminal service stopped unexpectedly.")
            if select.select([sys.stdin], [], [], 0.5)[0]:
                break
    finally:
        for child in reversed(children):
            stop(child)
        for path in (frontend, backend):
            if path.is_socket():
                path.unlink()
        os.close(lock)


stopping = False


def shutdown(*_):
    global stopping
    stopping = True


if __name__ == "__main__":
    os.umask(0o077)
    if os.getuid() == 0 or not os.isatty(0) or not os.environ.get("SSH_TTY"):
        sys.exit("Start from an unprivileged SSH session with a terminal (ssh -t).")
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)
    try:
        port = PORTS[platform.machine()]
        with open("/dev/tty", "w", buffering=1) as tty:
            session(Path("/run/user") / str(os.getuid()), port, Path.home(), tty)
    except (RuntimeError, OSError, sp.SubprocessError, KeyError) as error:
        sys.exit(f"Terminal start failed. {error}")
