"""One private foreground request per process. Never emit prompts or tracebacks."""
import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
MODELS = HERE.parent / "models-private"
MAX_LINE = 2 << 20


class Failure(Exception):
    pass


def need(condition, code="invalid_request"):
    if not condition:
        raise Failure(code)


def number(value, lo, hi):
    need(type(value) is int and lo <= value <= hi)
    return value


def identifier(value):
    need((type(value) is int and abs(value) < 2**63) or
         (type(value) is str and 0 < len(value) <= 200 and value.isprintable()))
    return value


def unique(pairs):
    result = dict(pairs)
    need(len(pairs) == len(result))
    return result


def safefile(path):
    need(not path.is_symlink() and path.resolve().is_relative_to(MODELS.resolve()), "unsafe_bundle")
    need(path.is_file() and path.stat().st_size > 0, "model_not_ready")
    return path


def header(path):
    path = safefile(path)
    with path.open("rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        need(0 < n <= (64 << 20), "invalid_weights")
        data = json.loads(f.read(n), object_pairs_hook=unique)
    data.pop("__metadata__", None)
    need(data and max(it["data_offsets"][1] for it in data.values()) + n + 8 == path.stat().st_size,
         "incomplete_weights")
    return data


def bundle(root):
    need(root.parent == MODELS and root.is_dir() and not MODELS.is_symlink()
         and not root.is_symlink(), "model_not_ready")
    for item in root.rglob("*"):
        need(not item.is_symlink(), "unsafe_bundle")
        if item.name.endswith((".part", ".incomplete")):
            raise Failure("model_not_ready")
        if item.suffix.lower() in (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".so", ".py", ".pyc"):
            raise Failure("unsafe_bundle")
        if item.name.endswith(".index.json"):
            index = json.loads(safefile(item).read_bytes())
            for name in set(index.get("weight_map", {}).values()):
                need(name == Path(name).name and name.endswith(".safetensors"), "unsafe_bundle")
                safefile(item.parent / name)


def available(minimum):
    # Check before CUDA initialization. This is a capacity check, not permission to evict.
    result = subprocess.run(["/usr/bin/nvidia-smi", "-i", "0", "--query-gpu=memory.free",
                             "--format=csv,noheader,nounits"], capture_output=True, timeout=8)
    need(result.returncode == 0 and result.stdout.strip().isdigit(), "cuda_unavailable")
    free = int(result.stdout.strip())
    need(free >= minimum, "insufficient_hbm")
    return free


def receive():
    line = sys.stdin.buffer.readline(MAX_LINE + 1)
    if not line:
        return None
    need(len(line) <= MAX_LINE)
    try:
        obj = json.loads(line, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise Failure("invalid_request") from None
    need(type(obj) is dict and "id" in obj)
    identifier(obj["id"])
    return obj


def serve(validate, run):
    # Keep the original stdout private from native dependencies, even on exceptions.
    output = os.fdopen(os.dup(1), "wb", buffering=0)
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    uid = None
    lock = None
    try:
        obj = receive()
        if obj is None:
            return
        uid = obj["id"]
        values = validate(obj)
        lock = os.fdopen(os.open(HERE / ".job.lock",os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600),"wb")
        os.fchmod(lock.fileno(), 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("busy") from None
        result = {"id": uid, **run(values)}
    except Failure as exc:
        result = {"id": uid, "error": str(exc)}
    except BaseException as exc:
        code = "out_of_memory" if isinstance(exc, MemoryError) or type(exc).__name__ == "OutOfMemoryError" else "runtime_failed"
        result = {"id": uid, "error": code}
    payload = memoryview(json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")
    while payload:
        n = output.write(payload)
        if not n:
            break
        payload = payload[n:]
    output.close()
    if lock is not None:
        lock.close()


def info(data):
    print(json.dumps(data, separators=(",", ":")), flush=True)
