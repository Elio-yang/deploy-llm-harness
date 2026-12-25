"""Private text-to-image driver. Only the fixed native worker receives the prompt."""
import base64
import hashlib
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import unicodedata
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from protocol import MODELS, Failure, available, info, need, number, serve

OWNER = os.getuid()
ROOT = MODELS / "moss-image-uncensored-q8"
COMPONENTS = ("MOSS-Image-Uncensored-Q8_0.gguf", "Qwen3.5-9B-Q8_0.gguf",
              "tokenizer/tokenizer.json", "vae/flux2-vae.safetensors")
SIZES = {(768, 768), (1024, 768), (768, 1024), (1024, 576),
         (576, 1024), (1152, 768), (768, 1152), (1024, 1024)}
STEPS = range(1, 81)
MAX_PROMPT = 16_384
WORKER_ERRORS = {11: "invalid_request", 12: "native_options", 20: "context_failed",
                 21: "access_policy", 22: "out_of_memory", 23: "load_failed",
                 24: "generation_failed", 25: "bad_image", 26: "bad_pixels", 28: "cuda_unavailable",
                 30: "prompt_too_long"}
# Reject options, adapters, media sources, paths and executable markup. Labels
# and ordinary scientific units stay text. The C++ layer escapes attention syntax.
CONTROL = re.compile(
    r"(?i)\bdata:(?:image|text|application)/|://|::|(?<!\w)--[a-z]|(?:^|\n)\s*-[pmo]\s+|[\\`]|\$[({]|"
    r"<\s*(?:[!|/?#]|[a-z_][\w.-]*\s*[:=>])|\[(?:lora|lyco|image|embed|controlnet)\s*[:=]|"
    r"\b(?:file|https?|ftp|javascript|lora|lyco|hypernet|embedding|controlnet|ipadapter|"
    r"negative[ _-]?prompt|sampler|scheduler|"
    r"script|dgl|include|import|load_model|load_image|save_image|eval|exec|system|"
    r"open|read_file|write_file|load_text_encoder|load_lora)\s*[:=(]|"
    r"\b(?:seed|steps|cfg(?:[ _-]?scale)?)\s*[:=]\s*[0-9+-]|"
    r"\b(?:var|let|import|include|exec|eval|source|return|function)\s+\w+\s*[=(;]|"
    r"(?-i:\bBREAK\b)|\([^\n()]{1,256}:\s*[-+]?(?:\d*\.?\d+)\s*\)|"
    r"\[[^\n\[\]]{1,256}:[^\n\[\]]{0,256}:\s*[\d.]+\]|__\w+__|"
    r"(?:^|[\s='\"(,;]|[~.])/(?:[\w.~]|/)|\w+/[\w.-]+\.[a-z][a-z0-9]*\b|"
    r"\b[\w.-]+\.(?:gguf|safetensors|pt|ckpt|dgl|onnx|sh|py)\b|"
    r"(?:^|\n)\s*(?:#!|from\s+\S+\s+import\s+|(?:import|curl|wget|bash|python3?)\s+)"
)


def caption(value):
    need(type(value) is str and value.strip())
    try:
        need(len(value.encode("utf-8")) <= MAX_PROMPT, "prompt_too_long")
    except UnicodeEncodeError:
        raise Failure("invalid_request") from None
    value = value.replace("\r\n", "\n").replace("\t", " ")
    need(all(ch == "\n" or ch.isprintable() for ch in value))
    compact = value
    # Keep diagram arrows, while rejecting angle-bracket tags, URLs and paths.
    for short, symbol in (("<->", "↔"), ("->", "→"), ("<-", "←")):
        value = value.replace(short, symbol)
    plain = unicodedata.normalize("NFKC", value)
    need(not CONTROL.search(plain))
    # The native parser repeats the substitutions before applying its own
    # guards. Preserve the compact representation if arrows would grow past 16 KiB.
    return value if len(value.encode("utf-8")) <= MAX_PROMPT else compact


def validate(req):
    need(set(req) == {"id", "prompt", "width", "height", "steps", "seed"})
    w, h = (number(req[k], 1, 1152) for k in ("width", "height"))
    steps = number(req["steps"], STEPS.start, STEPS.stop - 1)
    need((w, h) in SIZES)
    return w, h, steps, number(req["seed"], 0, 2147483647), caption(req["prompt"])


def packet(values):
    w, h, steps, seed, prompt = values
    data = prompt.encode("utf-8")
    need(len(data) <= MAX_PROMPT, "prompt_too_long")
    return struct.pack(">5I", w, h, steps, seed, len(data)) + data


def check_path(path, directory=False, private=False):
    status = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    need(kind(status.st_mode) and status.st_uid == OWNER and
         not status.st_mode & (0o077 if private else 0o022), "unsafe_bundle")
    if not directory:
        need(status.st_nlink == 1 and status.st_size > 0, "model_not_ready")
    return status


def inspect_bundle():
    try:
        for directory in (MODELS, ROOT, ROOT / "tokenizer", ROOT / "vae"):
            check_path(directory, directory=True)
        sizes = [check_path(ROOT / name).st_size for name in COMPONENTS]
        for i in (0, 1):
            with (ROOT / COMPONENTS[i]).open("rb") as f:
                need(f.read(4) == b"GGUF", "invalid_weights")
        return {"components": 4, "bytes": sum(sizes)}
    except OSError:
        raise Failure("model_not_ready") from None


def worker():
    try:
        for name in (".local-root", "moss-native.sha256"):
            check_path(HERE / name, private=True)
        base = (HERE / ".local-root").read_text().strip()
        need(re.fullmatch(r"/tmp/gh200-llm\.[A-Za-z0-9]+", base), "unsafe_runtime")
        b = Path(base)
        for directory in (b, b / "moss", b / "moss/bin"):
            check_path(directory, directory=True, private=True)
        exe = b / "moss/bin/moss-native"
        need(stat.S_IMODE(check_path(exe, private=True).st_mode) == 0o700, "unsafe_runtime")
        expected = (HERE / "moss-native.sha256").read_text().strip()
        digest = hashlib.sha256()
        with exe.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        need(digest.hexdigest() == expected, "native_mismatch")
        return exe
    except OSError:
        raise Failure("native_not_ready") from None


def diagnostic(code):
    # A supervisor probe may open a private FIFO for status codes only.
    # No such path is present in normal operation. Never send inputs or pixels.
    try:
        pipe = Path((HERE / ".local-root").read_text().strip()) / "moss/tmp/probe.fifo"
        st = pipe.lstat()
        if stat.S_ISFIFO(st.st_mode) and st.st_uid == OWNER and stat.S_IMODE(st.st_mode) == 0o600:
            fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                if stat.S_ISFIFO(os.fstat(fd).st_mode):
                    os.write(fd, code.encode("ascii") + b"\n")
            finally:
                os.close(fd)
    except OSError:
        pass


def invoke(values, check=False):
    args = [str(worker())]
    if check:
        args.append("--check")
    try:
        done = subprocess.run(args, input=packet(values), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=30 if check else 1700)
    except subprocess.TimeoutExpired:
        raise Failure("timeout") from None
    except OSError:
        raise Failure("native_unavailable") from None
    if done.returncode:
        status = f"native {done.returncode}"
        if done.returncode in (20, 23, 24, 28, 29) and re.fullmatch(rb"[0-9]+[ 0-9A-Za-z_.-]{0,420}\n", done.stdout):
            status += " category " + done.stdout.decode("ascii").strip()
        diagnostic(status)
        raise Failure(WORKER_ERRORS.get(done.returncode, "native_failed"))
    return done.stdout


def png(rgb, w, h):
    # Truecolour PNG with no ancillary chunks, filesystem calls or image metadata.
    stride = w * 3
    need(len(rgb) == stride * h, "bad_pixels")

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    raw = b"".join(b"\0" + rgb[i:i+stride] for i in range(0, len(rgb), stride))
    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(raw, 5)) + chunk(b"IEND", b""))


def generate(values):
    try:
        return render(values)
    except Failure as exc:
        diagnostic(str(exc))
        raise
    except Exception as exc:
        diagnostic(type(exc).__name__)
        raise


def render(values):
    need(os.environ.get("CUDA_VISIBLE_DEVICES") == "0", "cuda_unavailable")
    inspect_bundle()
    available(32768)
    w, h = values[:2]
    return {"png_base64": base64.b64encode(png(invoke(values), w, h)).decode("ascii")}


def main():
    if sys.argv[1:] == ["--check"]:
        need(os.environ.get("CUDA_VISIBLE_DEVICES") == "", "mask_required")
        rgb = invoke((1024, 1024, 20, 42, "A plain copper coil."), check=True)
        need(rgb == bytes((0, 1, 2, 253, 254, 255)), "invalid_transport")
        info({"native_options": True, "rgb_transport": True, "inference": False})
    elif sys.argv[1:] == ["--inspect"]:
        info(inspect_bundle())
    elif len(sys.argv) == 1:
        if stat.S_ISREG(os.fstat(1).st_mode):
            sys.exit(64)  # Refuse redirection of the JSON image to a regular file.
        serve(validate, generate)
    else:
        sys.exit(64)


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        info({"error": str(exc)})
        sys.exit(1)
