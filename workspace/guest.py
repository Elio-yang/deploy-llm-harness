"""Trusted job supervisor. Only runs as PID 1 in a fresh, private tmpfs sandbox."""
import base64
import json
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import sys

MAX_FILE = 8 << 20
MAX_BYTES = 16 << 20
MAX_OUTPUT = 24 << 10


class Rejected(Exception):
    pass


def execute(command):
    """Bound captured output and reap any surviving children before exporting."""
    output = bytearray()
    truncated = False
    with subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        close_fds=True,
    ) as child, selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        os.set_blocking(child.stdout.fileno(), False)
        done = False
        while True:
            if not done and child.poll() is not None:
                # Only this namespace's reaper can reach this code. No host PIDs
                # or other projects exist in its process namespace.
                if os.getpid() != 1 or os.getuid() != 65534:
                    raise Rejected("sandbox_failed")
                try:
                    os.kill(-1, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                while True:
                    try:
                        os.waitpid(-1, 0)
                    except ChildProcessError:
                        break
                done = True
            if selector.select(0.04):
                chunk = os.read(child.stdout.fileno(), 65536)
                if not chunk:
                    if done:
                        break
                    child.wait()
                    continue
                space = MAX_OUTPUT - len(output)
                output.extend(chunk[:space])
                truncated |= len(chunk) > space
            elif done:
                break
    if child.returncode in (-signal.SIGXFSZ, 128 + signal.SIGXFSZ):
        raise Rejected("quota")
    if child.returncode in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
        raise Rejected("timeout")
    if child.returncode < 0:
        raise Rejected("sandbox_failed")
    return child.returncode, output.decode("utf-8", errors="replace"), truncated


def snapshot(scratch):
    """Export bytes only, after every writer has exited. Never traverse links."""
    files, count, total = {}, 0, 0
    dirs = [Path(".")]
    while dirs:
        for p in dirs.pop().iterdir():
            if p == scratch:
                continue
            if len(os.fsencode(p)) > 240 or len(p.parts) > 16:
                raise Rejected("invalid_snapshot")
            info = p.lstat()
            if stat.S_ISDIR(info.st_mode):
                count += 1
                if count > 512:
                    raise Rejected("quota")
                dirs.append(p)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total += info.st_size
                if len(files) >= 256 or total > MAX_BYTES or info.st_size > MAX_FILE:
                    raise Rejected("quota")
                files[str(p)] = base64.b64encode(p.read_bytes()).decode("ascii")
            else:
                raise Rejected("invalid_snapshot")
    return files


def main():
    if (os.getpid() != 1 or os.getuid() != 65534 or os.getgid() != 65534
            or os.getcwd() != "/workspace" or os.path.exists("/proc/self")
            or not os.statvfs("/").f_flag & os.ST_RDONLY
            or os.stat("/workspace").st_dev == os.stat("/").st_dev
            or os.listdir(".")):
        raise Rejected("sandbox_unavailable")
    os.umask(0o077)
    job = json.load(sys.stdin)
    sys.stdin.close()
    scratch = Path(os.readlink("/tmp")).relative_to("/workspace")
    scratch.mkdir()
    for name, data in job.pop("files").items():
        path = Path(name)
        path.parent.mkdir(exist_ok=True, parents=True)
        payload = base64.b64decode(data, validate=True)
        path.write_bytes(payload)
        if payload.startswith((b"#!", b"\x7fELF")):
            path.chmod(0o700)
    rc, output, cut = execute(job["command"])
    return dict(files=snapshot(scratch), output=output, truncated=cut, exit_code=rc)


if __name__ == "__main__":
    try:
        result = main()
    except Rejected as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "sandbox_failed"}
    print(json.dumps(result, separators=(",", ":"), ensure_ascii=True), flush=True)
