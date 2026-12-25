#!/usr/bin/env bash
# Local chat by default. Pass "serve" for the loopback web UI and API.
set -euo pipefail
host_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root=$(dirname -- "$host_dir")
runtime="$host_dir/bin"
prefix="$root/models/qwen4-heretic-v3/q8/Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q8_K_XL"
first="$prefix-00001-of-00002.gguf"
second="$prefix-00002-of-00002.gguf"

if [[ ! -s "$first" || ! -s "$second" ]]; then
    echo "Both Q8 parts are required. Run python3 \"$root/tools/download_qwen4.py\" --format q8" >&2
    exit 1
fi

# Use the CPU binaries unless the caller provides a CUDA allocation.
if [[ -n "${CUDA_VISIBLE_DEVICES-}" && "$CUDA_VISIBLE_DEVICES" != -1 ]]; then
    ui="$root/runtime/llama-ui-yang/cuda"
    export LD_LIBRARY_PATH="/usr/local/cuda-12.8/lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
else
    runtime="$runtime/cpu"
    ui="$root/runtime/llama-ui-yang/cpu"
fi
context=1048576
args=(
    --offline --model "$first" --jinja
    --threads 64
)
# Qwen rejects a forced effort when the caller disables thinking.
effort=${LLAMA_ARG_REASONING_EFFORT:-xhigh}
if [[ ${LLAMA_ARG_REASONING:-} == off ]]; then effort=; fi
for arg in "$@"; do
    case "$arg" in
        -rea|--reasoning|--reasoning=*|--reasoning-effort|--reasoning-effort=*) effort= ;;
    esac
done
if [[ -n $effort ]]; then args+=(--reasoning-effort "$effort"); fi
if [[ ${1-} == serve ]]; then
    shift
    # Llama Chat saves on the client. Keep prompts out of server files and logs.
    ulimit -c 0
    if [[ ! -s "$ui/index.html" || ! -s "$ui/yang/qwen.svg" ]]; then
        echo "Build the shared web interface first with python3 $root/web/build.py" >&2
        exit 1
    fi
    slots=2
    # llama-server divides the total context among its parallel slots.
    exec "$runtime/llama-server" "${args[@]}" --alias qwen4-v3-q8 \
        --host 127.0.0.1 --port 8080 --parallel "$slots" --ui --path "$ui" --no-agent \
        --cors-origins localhost \
        --log-disable --cache-ram 0 --no-cache-idle-slots \
        --ctx-size "$((context * slots))" "$@"
fi
exec "$runtime/llama-cli" "${args[@]}" --ctx-size "$context" "$@"
