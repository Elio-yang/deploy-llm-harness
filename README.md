# Deploy LLM Harness

Run Qwen4 Heretic v3 Q8 on Linux, open Llama Chat from a laptop, and point Codex, OpenCode or Claude Code at the same local endpoint. This repository contains build scripts, launchers, client configurations and verification tools. **Model weights and executables are separate downloads.**

| Profile | Inference | Context per request | Browser on the laptop |
|---|---|---|---|
| [GH200](gh200/README.md) | ARM64, CUDA 13.5, Hopper and Grace | Two slots of 1,048,576 tokens | `127.0.0.1:18080` |
| [CPU](cpu/qwen4.sh) | Linux x86-64, 64 threads by default | Two slots of 1,048,576 tokens | `127.0.0.1:8080` |
| Optional x86 GPU | Linux x86-64 with a CUDA 12.8 SM90 build | Same configured capacity, subject to memory | `127.0.0.1:8080` |

Both servers use [llama.cpp b13368](https://github.com/ggml-org/llama.cpp/tree/b13368), alias `qwen4-v3-q8` and default reasoning effort `xhigh`. Each window includes the prompt and generated tokens. A million-token prefill can delay another request. [See what the benchmark measured](gh200/README.md#measurements).

### Browser tools

The [workspace guide](workspace/README.md) covers the combined Mac tunnel, project sidebar, OpenCode adapter, full-text reader and GH200 image previews. Use `/figure` to draft a prompt with Qwen4, then review it before allocating the GPU. Qwen Image and MOSS each accept up to 16,384 UTF-8 bytes. See the [development log](STATUS.md) for feature status.

## 1. Prepare a Linux inference host

Use a trusted account on a host where you have permission to run inference. The server binds to loopback without an API key. **Other accounts on that machine may be able to reach it.** Keep SSH forwards on loopback. The optional authenticated terminal is a separate service.

Install Git, Bash, Python 3.10+ with venv, a C++ compiler, CMake, Ninja, curl, file, OpenSSL, iproute2 and tmux. Building the browser UI also requires Node.js 24, npm and GNU patch. For GH200, use an available GPU 0 with the CUDA toolkit at `/usr/local/cuda-13.5`. The reference needs roughly 90 GiB of HBM and 23 GiB of host memory at runtime. The CPU configuration needs enough memory for both model parts, context caches and working buffers.

```bash
git clone https://github.com/Elio-yang/deploy-llm-harness.git
cd deploy-llm-harness
python3 -m venv .venv
.venv/bin/python -m pip install huggingface_hub
.venv/bin/python tools/download_qwen4.py --format q8 --dry-run
```

Review the [model release and terms](https://huggingface.co/OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF). The Q8 download is about 62 GB. Allow additional space for build files. If you already have the two pinned parts, place them at the paths in [the checksum manifest](tools/qwen4.sha256) and skip the download.

```bash
.venv/bin/python tools/download_qwen4.py --format q8
sha256sum -c tools/qwen4.sha256
python3 web/build.py
```

The UI builder verifies the upstream archive and generates separate welcome panels in `runtime/llama-ui-yang/`. The browser stores conversations in IndexedDB. Use the same browser profile, hostname and local port to return to them. Enable **Conversation tabs** in desktop settings to retain drafts while switching chats. Copy unsent text before refreshing.

## 2. Build and serve

Choose one profile. The build scripts fetch the pinned source and check its SHA-256. Set `BUILD_JOBS` to limit parallel compilation.

**GH200**

```bash
./gh200/build.sh
./gh200/trial.sh start
./gh200/trial.sh status
```

The server runs in tmux session `qwen4-gh01`. Loading can take several minutes. Use `./gh200/trial.sh stop` after both slots are idle. The launcher checks the process and listener before interrupting it. For a foreground launch, use `./qwen4.sh serve` instead of starting tmux.

**x86-64 CPU**

```bash
./cpu/build.sh
CUDA_VISIBLE_DEVICES= ./qwen4.sh serve
```

Stop the foreground server with Ctrl+C. For interactive local chat on x86-64, omit `serve`. The optional `./cpu/build.sh cuda` targets SM90 and installs separate binaries. Only select CUDA with an explicitly allocated device and sufficient memory.

## 3. Check the API and open the UI

From another shell on the inference host, run the health check. The optional probe uses two short synthetic prompts and requires free slots.

```bash
python3 tools/check_server.py
python3 tools/check_server.py --probe
```

The local base URL is `http://127.0.0.1:8080/v1`. The server supports Chat Completions, Responses and Anthropic Messages. To open GH200 chat from a laptop, set the SSH destination to your own account and host.

```bash
REMOTE=user@your-host
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=60 \
  -L 127.0.0.1:18080:127.0.0.1:8080 "$REMOTE"
```

Keep the SSH window open and visit [GH200 chat](http://127.0.0.1:18080/). For the CPU profile, change the local port to 8080. To use the **Terminal** button, follow the [combined SSH and password setup](terminal/README.md). A chat-only tunnel does not start a shell.

## 4. Connect a coding client

[Install the clients](harnesses/README.md) on the Linux host first. Invoke the launcher **from the project the agent should work on**. Set the absolute path before changing directories.

```bash
ROOT="$PWD"
cd /path/to/your/project
"$ROOT/qagent.sh" codex
# Or choose one of the other clients
"$ROOT/qagent.sh" opencode
"$ROOT/qagent.sh" claude
```

Tools run with the client account's permissions. Keep the client's approval prompts enabled. The model server runs with `--no-agent`. The launchers disable routine server request logs and disk prompt saving. Browser history, agent sessions and data held in working memory have separate lifetimes.

For public web and paper searches, opt into [research MCP](research/README.md) for one invocation.

```bash
QWEN_RESEARCH=1 "$ROOT/qagent.sh" codex
```

Only approve public keywords. Queries leave the machine for Exa, OpenAlex or Crossref. Check returned sources before relying on them. Keep confidential files, credentials and unpublished work out of queries.

## Checks that need no weights

```bash
python3 -B research/test_server.py -v
python3 -B harnesses/test_codex_research.py -v
```

The tests use sample records and a temporary loopback HTTP server. They make no requests to search providers. For live coding, research, browser and terminal checks, see the [client guide](harnesses/README.md), [GH200 guide](gh200/README.md) and [terminal guide](terminal/README.md).

## Repository contents

| Location | Purpose |
|---|---|
| [cpu](cpu) and [gh200](gh200) | Native builds, launchers and performance probes |
| [web](web) | Welcome panel, terminal link, icons and their license notices |
| [harnesses](harnesses) | Local provider settings and Codex Responses adapter |
| [research](research) | Read-only stdio MCP search server |
| [terminal](terminal) | SSH-scoped authenticated browser terminal |
| [tools](tools) | Model checksums, downloader and bounded smoke tests |

Keep downloaded weights, binaries, local client state, logs and benchmark results out of Git. Check `git diff --cached --stat` before publishing changes.
