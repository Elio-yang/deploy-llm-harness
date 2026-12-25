"""Fetch Heretic v3 into the project. Defaults to Q8 only. Requires huggingface_hub."""

import argparse
import hashlib
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "models" / "qwen4-heretic-v3"
os.environ["HF_HOME"] = str(ROOT / ".hf-cache")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")

from huggingface_hub import HfApi, hf_hub_download

MODEL = "Qwen4-35B-A3B-Uncensored-Heretic-v3"
RELEASES = {
    "bf16": (f"OS-Software/{MODEL}", "f007c8c8a042a62c4e42eeb95e9003f3b560696e"),
    "q8": (f"OS-Software/{MODEL}-GGUF", "a31d2884817f3a887bf3df014d9ac4106a287b18"),
}
Q8_PARTS = {f"{MODEL}-UD-Q8_K_XL-{i:05d}-of-00002.gguf" for i in (1, 2)}


def files_for(fmt):
    repo, revision = RELEASES[fmt]
    info = HfApi().model_info(repo, revision=revision, files_metadata=True, token=False)
    files = {f.rfilename: f for f in info.siblings}
    if fmt == "q8":
        # The GGUF repo also contains older releases and unrelated quantizations.
        keep = Q8_PARTS | {"LICENSE", "NOTICE.txt", "README.md"}
        files = {name: f for name, f in files.items() if name in keep}
        required = Q8_PARTS
    else:
        # Keep the processor, tokenizer and config files alongside the weights.
        required = {f"model-{i:05d}-of-00033.safetensors" for i in range(1, 34)}
        required.update({"config.json", "model.safetensors.index.json", "tiktoken.model"})
    if missing := required.difference(files):
        raise RuntimeError(f"Missing release files in {repo}: {sorted(missing)}")
    return files


def verify(path, file):
    if path.stat().st_size != file.size:
        raise RuntimeError(f"Unexpected file size for {path}")
    if file.lfs:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(8 * 1024 * 1024):
                digest.update(chunk)
        if digest.hexdigest() != file.lfs.sha256:
            raise RuntimeError(f"SHA-256 mismatch for {path}. Move it aside and retry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=["both", *RELEASES], default="q8")
    parser.add_argument("--dry-run", action="store_true", help="Check remote sizes without downloading weights")
    args = parser.parse_args()
    formats = RELEASES if args.format == "both" else [args.format]
    plan = {}
    needed = 0
    for fmt in formats:
        files = plan[fmt] = files_for(fmt)
        size = sum(f.size for f in files.values())
        print(f"{fmt}: {len(files)} files, {size / 1e9:.2f} GB in {DEST / fmt}")
        for name, file in files.items():
            path = DEST / fmt / name
            if not path.is_file() or path.stat().st_size != file.size:
                needed += file.size

    free = shutil.disk_usage(ROOT).free
    print(f"Additional space estimated at {needed / 1e9:.2f} GB, {free / 1e9:.2f} GB free.")
    if needed > free:
        raise RuntimeError("Insufficient project space for the selected files.")
    if args.dry_run:
        return

    for fmt, files in plan.items():
        repo, revision = RELEASES[fmt]
        for name, file in files.items():
            path = hf_hub_download(repo, name, revision=revision, local_dir=DEST / fmt, token=False)
            print(f"Checking {fmt}/{name}", flush=True)
            verify(Path(path), file)
        print(f"{fmt} ready in {DEST / fmt}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"Download stopped. {error}") from None
