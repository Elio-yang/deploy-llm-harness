#!/usr/bin/env python3
"""Build the research composer against pinned Llama Chat b13368 sources."""
import argparse
import hashlib
import html
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
URL = "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b13368"
SHA256 = "81e1232e7d10e175aeb1fcde4457c8f560475883c227639f18e7a7d995039f19"
PROFILES = {
    "gh200": ("GH200", "NVIDIA GH200", "nvidia.svg", 18081),
    "cpu": ("x86-64", "x86-64 · CPU", "cpu.svg", 18082),
    "cuda": ("x86-64", "NVIDIA CUDA", "nvidia.svg", 18082),
}


def compile_chat(source, archive_path):
    if archive_path:
        archive = archive_path.read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=90) as response:
            archive = response.read()
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise SystemExit("Unexpected Llama Chat archive checksum")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as pack:
        for member in pack:
            if not member.isfile() or not member.name.startswith("llama.cpp-b13368/ui/"):
                continue
            dest = (source / member.name).resolve()
            if not dest.is_relative_to(source):
                raise ValueError(member.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(pack.extractfile(member).read())
    app = source / "llama.cpp-b13368/ui/apps/chat"
    subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i", HERE / "chat.patch"],
                   cwd=app, check=True)
    shutil.copytree(HERE / "chat", app / "src/lib/research")
    shutil.copyfile(HERE.parent / "STATUS.md", app / "src/lib/research/STATUS.md")
    env = dict(os.environ, LLAMA_BUILD_NUMBER="b13368", VITE_PUBLIC_AGENTIC="true")
    env.pop("LLAMA_UI_OUT_DIR", None)
    subprocess.run(["npm", "ci", "--ignore-scripts", "--legacy-peer-deps", "--no-audit",
                    "--no-fund"], cwd=app, env=env, check=True)
    subprocess.run(["npm", "run", "build"], cwd=app, env=env, check=True)
    return app / "dist"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--archive", type=Path, help="Local llama.cpp b13368 source tarball")
    inputs.add_argument("--compiled", type=Path, help="Prebuilt research-enabled chat dist directory")
    parser.add_argument("--output", type=Path, default=HERE.parent / "runtime/llama-ui-yang")
    parser.add_argument("--profile", choices=tuple(PROFILES), help="Build one profile only")
    args = parser.parse_args()
    ui_version = (HERE / "VERSION").read_text().strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", ui_version):
        raise SystemExit("Expected major.minor.patch in web/VERSION")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        source = args.compiled or compile_chat(Path(tmp).resolve(), args.archive)
        original = (source / "index.html").read_text()
        assert original.count("</head>") == original.count("</body>") == 1
        for profile, (host, chip, icon, port) in PROFILES.items():
            if args.profile and args.profile != profile:
                continue
            site = args.output / profile
            site.mkdir(exist_ok=True)
            for item in source.iterdir():
                if item.name in {"index.html", "service-worker.js", "build.json"}:
                    continue
                if item.is_dir():
                    shutil.copytree(item, site / item.name, dirs_exist_ok=True)
                else:
                    shutil.copyfile(item, site / item.name)
            shutil.copytree(HERE / "assets", site / "yang", dirs_exist_ok=True)
            markup = (HERE / "welcome.html").read_text()
            for key, val in dict(host=host, chip=chip, icon=icon, port=port, uiVersion=ui_version).items():
                markup = markup.replace("{{" + key + "}}", html.escape(str(val)))
            css = (HERE / "welcome.css").read_text()
            js = (HERE / "welcome.js").read_text()
            providers = (HERE / "providers.js").read_text()
            assert "</script" not in providers.lower()
            page = original.replace("</head>", "<style>" + css + "</style><script>" + providers + "</script></head>")
            page = page.replace("</body>", markup + "<script>" + js + "</script></body>")
            # Change only the app shell cache name. Existing chats stay in IndexedDB.
            version = hashlib.sha256(page.encode()).hexdigest()[:12]
            worker = (source / "service-worker.js").read_text()
            worker, count = re.subn(r"llama-ui-\$\{\w+\}", "llama-ui-yang-" + version, worker)
            if count != 1:
                raise SystemExit("Unexpected UI worker cache format")
            metadata = json.loads((source / "build.json").read_text())
            metadata.update(uiVersion=ui_version, uiBuild=version)
            for filename, text in (("build.json", json.dumps(metadata) + "\n"),
                                   ("index.html", page), ("service-worker.js", worker)):
                path = site / filename
                new = path.with_suffix(".new")
                new.write_text(text)
                new.replace(path)
            print(f"{host}: {chip} -> {site}")


if __name__ == "__main__":
    main()
