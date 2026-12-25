# GH200 browser workspace and image previews

Start with a private, owner-controlled checkout and a running [Qwen4 trial](../README.md). Use the same non-root account and tmux environment for installation, probes and SSH. Each optional model stays disabled until its own probe succeeds.

## Set up the owner account

The workspace uses a private home directory, systemd user sessions, cgroup v2, unprivileged user namespaces and bubblewrap. The optional reader also needs `setpriv` and `pdftotext`. Run from the repository root on GH200.

```bash
umask 077
chmod 700 gh200 gh200/multimodel-runtime
chmod go-w gh200/{trial,serve}.sh gh200/multimodel-runtime/*
./gh200/fetch-clients.sh
./terminal/install.sh
./terminal/vendor-web.sh
python3 -IBS workspace/install.py
./reader/manage.sh start
id -u
pwd
```

The installer checks the ARM64 OpenCode digest and creates a versioned release under `~/.local/share/qwen-workspace-service`. The installation records the host, user ID, checkout and tmux location locally. Rerun the installer after changing the helper or moving the checkout. Workspace files persist on the host by project. Review permissions before connecting a project to chat. The terminal provides a full shell under your own account.

## Connect from macOS

Copy [qwen-mac.command](../tools/qwen-mac.command) to the Mac, enable key-based SSH and verify host keys first. Replace the examples with the account, UID and checkout path above. Set `QWEN_JUMP=user@gateway` only if you use a jump host.

```bash
export QWEN_REMOTE=user@your-host QWEN_UID=1000
export QWEN_ROOT=/home/user/deploy-llm-harness
sh ~/qwen-mac.command --reconnect
```

Open [chat](http://127.0.0.1:18080/) and leave the SSH window open. Enter its workspace code in the private panel. The terminal uses a separate temporary password. Reconnects issue fresh credentials. The tunnel forwards chat, terminal, reader and workspace on laptop ports 18080, 18081, 18083 and 18084 respectively. Web Search is opt-in and can send queries and URLs to external providers.

## Enable an image worker

Review the model repository and terms in the [manifest](../gh200/evaluation-files.json). Set `ENGINE=image` for Qwen Image or `ENGINE=moss` for MOSS. The first command lists the planned download. The second fetches and verifies the large files into the ignored `gh200/models-private` directory.

```bash
ENGINE=image
python3 -IBS gh200/stage_evaluation.py --model "$ENGINE"
python3 -IBS gh200/stage_evaluation.py --model "$ENGINE" --fetch
```

Follow the [worker build instructions](../gh200/multimodel-runtime/RECOVERY.md) for that engine. From the checkout root, reserve an idle maintenance window. The second command runs a real 16 KiB prompt on GPU 0, temporarily stops the shared Qwen4 trial, checks the result in memory and verifies that Qwen4 restarts. Repeat per engine. The supervisor writes a verification stamp after success.

```bash
"./gh200/multimodel-runtime/$ENGINE.sh" --check
python3 -IBS workspace/studio_runner.py --probe-long "$ENGINE"
```

## Draft and render

In chat, use either example or choose the private model directly from `/model`.

```text
/figure --model qwen --aspect 16:9 Draw the stages of a compiler.
/figure --model moss --steps 35 --aspect 4:3 --seed 42 Draw a four-stage pipeline.
```

Qwen4 proposes a draft. Review the prompt, aspect, steps (1–80) and seed in the private panel. The live counter measures the final prompt in UTF-8 bytes. Both image workers accept up to 16,384 bytes. Confirm **Run on GPU** to start the exclusive job. Keep the tab and tunnel open. Use **Save PNG** for a local copy. The image response stays in memory and the service writes no generated image file to the server. Text entered in chat follows the browser's chat history settings.

To check validation offline without model weights, run the following from the checkout root.

```bash
python3 -IBS workspace/test_studio.py
python3 -IBS workspace/test_studio_runner.py
CUDA_VISIBLE_DEVICES='' python3 -IBS gh200/multimodel-runtime/test_prompt_limits.py Limits.test_boundaries
```
