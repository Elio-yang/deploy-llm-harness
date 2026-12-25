#!/usr/bin/env python3
"""Brand Llama Chat b13368 without changing its chat or storage implementation."""
import argparse
import hashlib
import html
import io
from pathlib import Path
import shutil
import tarfile
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
URL = "https://huggingface.co/buckets/ggml-org/llama-ui/resolve/b13368/dist.tar.gz"
SHA256 = "6362dd4391467b2fa53f2bfa4a4784cf248aab5c0f3c4a5240d76bcf4c25873e"
PROFILES = {
    "gh200": ("GH200", "NVIDIA GH200", "nvidia.svg", 18081),
    "cpu": ("x86-64", "x86-64 · CPU", "cpu.svg", 18082),
    "cuda": ("x86-64", "NVIDIA CUDA", "nvidia.svg", 18082),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Local b13368 dist.tar.gz")
    parser.add_argument("--output", type=Path, default=HERE.parent / "runtime/llama-ui-yang")
    args = parser.parse_args()
    if args.archive:
        archive = args.archive.read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=90) as response:
            archive = response.read()
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise SystemExit("Unexpected Llama Chat archive checksum")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as pack:
            for member in pack:
                if not member.isfile():
                    continue
                dest = (source / member.name).resolve()
                if not dest.is_relative_to(source):
                    raise ValueError(member.name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(pack.extractfile(member).read())
        original = (source / "index.html").read_text()
        assert original.count("</head>") == original.count("</body>") == 1
        for profile, (host, chip, icon, port) in PROFILES.items():
            site = args.output / profile
            site.mkdir(exist_ok=True)
            for item in source.iterdir():
                if item.name in {"index.html", "service-worker.js"}:
                    continue
                if item.is_dir():
                    shutil.copytree(item, site / item.name, dirs_exist_ok=True)
                else:
                    shutil.copyfile(item, site / item.name)
            shutil.copytree(HERE / "assets", site / "yang", dirs_exist_ok=True)
            markup = (HERE / "welcome.html").read_text()
            for key, val in dict(host=host, chip=chip, icon=icon, port=port).items():
                markup = markup.replace("{{" + key + "}}", html.escape(str(val)))
            css = (HERE / "welcome.css").read_text()
            js = (HERE / "welcome.js").read_text()
            page = original.replace("</head>", "<style>" + css + "</style></head>")
            page = page.replace("</body>", markup + "<script>" + js + "</script></body>")
            # Change only the app shell cache name. Existing chats stay in IndexedDB.
            version = hashlib.sha256(page.encode()).hexdigest()[:12]
            worker = (source / "service-worker.js").read_text()
            assert worker.count("llama-ui-${a}") == 1
            worker = worker.replace("llama-ui-${a}", "llama-ui-yang-" + version)
            for filename, text in (("index.html", page), ("service-worker.js", worker)):
                path = site / filename
                new = path.with_suffix(".new")
                new.write_text(text)
                new.replace(path)
            print(f"{host}: {chip} -> {site}")


if __name__ == "__main__":
    main()
