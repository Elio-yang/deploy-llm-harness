#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")"
[[ $(uname -s) = Linux && $(uname -m) = aarch64 ]] || { echo 'Only for an ARM64 GH200 host' >&2; exit 1; }
export PATH=/usr/bin:/bin
ulimit -c 0
[[ "${CUDA_VISIBLE_DEVICES-0}" = 0 ]] || { echo 'Expected access to GPU 0' >&2; exit 1; }
[[ $(nvidia-smi --query-gpu=name --format=csv,noheader) =~ ^NVIDIA\ GH200[^[:cntrl:]]*$ ]] ||
    { echo 'Requires one visible GH200' >&2; exit 1; }
apps=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader)
info=$(nvidia-smi --query-gpu=memory.free,utilization.gpu,mig.mode.current --format=csv,noheader,nounits)
IFS=, read -r avail util mig <<< "$info"
[[ -z $apps && $mig = ' Disabled' && $avail -gt 97000 && $util -lt 5 ]] || { echo "GPU busy or partitioned ($info)"; exit 1; }
bound=$(ss -H -lnt 'sport = :8080')
[[ -z $bound ]] || { echo 'Port occupied'; exit 1; }
model=../models/qwen4-heretic-v3/q8/Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q8_K_XL
[[ -s $model-00001-of-00002.gguf && -s $model-00002-of-00002.gguf ]]
# Only the synthetic benchmark runner opts into diagnostic output.
diagnostics=(--log-disable)
if [[ ${1-} = --benchmark ]]; then
    (( $# >= 4 )) || { echo 'Expected explicit benchmark recipe' >&2; exit 2; }
    shift
    diagnostics=(-lv 4)
fi
# The deployed profile uses eight threads. Benchmark recipes default to the 64-thread reference.
if (( $# == 0 )); then set -- grace 1048576 2 f16 8 512; fi
(( $# >= 3 && $# <= 6 )) || { echo 'Usage: serve.sh [placement tokens_per_slot slots [kv [threads [ubatch]]]]'; exit 2; }
place=$1; size=$2; slots=$3; kv=${4:-f16}; threads=${5:-64}; ub=${6:-512}
[[ $size =~ ^[0-9]+$ && $slots =~ ^[12]$ && $threads =~ ^[0-9]+$ && $ub =~ ^[0-9]+$ ]]
((size >= 4096 && size <= 1048576 && threads <= 72 && threads >= 1 && ub >= 32 && ub <= 2048))
case $kv in f16|q8_0|q4_0) ;; *) exit 2 ;; esac
args=()
vars=()

case $place in
    lazy) args=(--load-mode mmap --lazy-mode auto) ;;
    grace) args=(--load-mode none --lazy-mode off) ;;
    hbm) args=(--load-mode none --lazy-mode off -ot '^per_layer_token_embd[.]weight$=CUDA0') ;;
    managed) args=(--load-mode none --lazy-mode off -ot '^per_layer_token_embd[.]weight$=CUDA0'); vars+=(GGML_CUDA_ENABLE_UNIFIED_MEMORY=1) ;;
    moe4) args=(--load-mode none --lazy-mode off --n-cpu-moe 4) ;;
    *) exit 2 ;;
esac
if [[ ${diagnostics[0]} = --log-disable ]]; then
    ui=$(realpath -e ../runtime/llama-ui-yang/gh200)
    for asset in index.html service-worker.js yang/qwen.svg yang/llama.svg yang/nvidia.svg; do
        [[ -r "$ui/$asset" && -s "$ui/$asset" ]] ||
            { echo "Missing welcome UI asset: $asset" >&2; exit 1; }
    done
    grep -Fq 'NVIDIA GH200' "$ui/index.html" && grep -Fq 'yang-welcome' "$ui/index.html" ||
        { echo 'Unexpected GH200 UI' >&2; exit 1; }
    args+=(--path "$ui")
    vars+=(CUDA_CACHE_DISABLE=1)
    exec >/dev/null 2>&1
fi
exec env -i PATH="$PATH" HOME="$HOME" LANG=C.UTF-8 CUDA_VISIBLE_DEVICES=0 LD_LIBRARY_PATH=/usr/local/cuda-13.5/lib64 "${vars[@]}" \
    ./bin/llama-server --offline -m "$model-00001-of-00002.gguf" --alias qwen4-v3-q8 \
    --host 127.0.0.1 --port 8080 --ui --no-agent --cors-origins localhost "${diagnostics[@]}" --jinja --reasoning-effort xhigh --threads "$threads" \
    --parallel "$slots" --ctx-size "$((size * slots))" --no-kv-unified --flash-attn on \
    -ctk "$kv" -ctv "$kv" -ub "$ub" --gpu-layers all --fit off --cache-ram 0 --no-cache-idle-slots --ctx-checkpoints 0 "${args[@]}"
