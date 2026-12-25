"""Metadata-only checks for a live GH200 trial. Never prints response bodies."""
from pathlib import Path
import argparse
import gzip
import http.client
import json
import os
import stat
import subprocess

GH = Path(__file__).resolve().parent
MODEL = "qwen4-v3-q8"


def request(path, body=None, host="127.0.0.1:8080", status=200):
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
    try:
        c.request("GET" if body is None else "POST", path,
                  None if body is None else json.dumps(body),
                  {"Host": host, "Origin": "http://" + host, "Accept-Encoding": "gzip",
                   "Content-Type": "application/json", "Connection": "close"})
        r = c.getresponse()
        assert r.status == status, (path, r.status)
        data = r.read()
        return gzip.decompress(data) if r.getheader("Content-Encoding") == "gzip" else data
    finally:
        c.close()


def verify(assets=None, previous=None):
    if not __debug__ or os.uname().machine != "aarch64":
        raise RuntimeError("Requires an ARM64 GH200 host and normal Python assertions")
    pid = int(subprocess.check_output(["tmux", "display-message", "-p", "-t",
                                      "=qwen4-gh01:server.0", "#{pane_pid}"]))
    if previous is not None:
        assert previous == pid
    proc = Path("/proc") / str(pid)
    assert proc.stat().st_uid == os.getuid()
    assert (proc / "exe").resolve() == GH / "bin/llama-server"
    assert (proc / "cwd").resolve() == GH
    listeners = subprocess.check_output(["ss", "-H", "-lntp", "sport = :8080"], text=True)
    assert f"pid={pid}," in listeners and "127.0.0.1:8080" in listeners
    args = (proc / "cmdline").read_bytes().decode().split("\0")
    assert {"--ui", "--no-agent", "--log-disable", "--no-cache-idle-slots", "--no-kv-unified"} <= set(args)
    assert not any(x.startswith(("--slot-save", "--log-prompts", "--log-file", "--lookup-cache", "--log-jsonl")) for x in args)
    for flag, value in {"--cache-ram": "0", "--ctx-checkpoints": "0", "--reasoning-effort": "xhigh",
                        "--threads": "8", "--parallel": "2", "--ctx-size": "2097152",
                        "-ctk": "f16", "-ctv": "f16", "--lazy-mode": "off"}.items():
        assert args[args.index(flag)+1] == value, flag
    assert all(os.readlink(proc / "fd" / n) == "/dev/null" for n in ("1", "2"))
    assert b"CUDA_CACHE_DISABLE=1" in (proc / "environ").read_bytes().split(b"\0")
    for fd in (proc / "fd").iterdir():
        try:
            if stat.S_ISREG(fd.stat().st_mode):
                flags = int((proc / "fdinfo" / fd.name).read_text().split("flags:")[1].split()[0], 8)
                assert flags & os.O_ACCMODE == os.O_RDONLY, "Writable file"
        except FileNotFoundError:
            continue
    writes = int((proc / "io").read_text().split("\nwrite_bytes: ")[1].split()[0])
    assert writes == 0, "Nonzero process storage writes require inspection"
    assert json.loads(request("/health"))["status"] == "ok"
    props = json.loads(request("/props"))
    assert props["model_alias"] == MODEL and props["total_slots"] == 2 and props["ui"]
    assert not props["cors_proxy_enabled"]
    request("/tools", status=403)
    slots = json.loads(request("/slots"))
    assert len(slots) == 2 and all(s["is_processing"] is False and s["n_ctx"] == 1048576 for s in slots), "Busy or unexpected slots"

    def template(**opts):
        return json.loads(request("/apply-template", dict(messages=[{"role": "user", "content": "test"}], **opts)))["prompt"]

    assert template() == template(reasoning_effort="xhigh") != template(reasoning_effort="off")
    if assets is not None:
        assets = Path(assets).resolve(strict=True)
        assert Path(args[args.index("--path")+1]).resolve() == assets
        index = (assets / "index.html").read_bytes()
        assert index and b"qwen-memory.js" not in index
        for host in ("127.0.0.1:8080", "127.0.0.1:18080"):
            assert request("/", host=host) == index and request("/index.html", host=host) == index
    print("PASS", pid, "health, two idle 1M slots, xhigh, tools off, disk logging off, zero storage writes", flush=True)
    return pid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path)
    options = parser.parse_args()
    verify(options.assets)
