#!/bin/bash
set -eu
umask 077
ulimit -c 0
here=$(cd -P -- "$(/usr/bin/dirname -- "$0")" && pwd)
cd "$here"
test "$(stat -c '%u:%a' .)" = "${UID}:700"
read -r base <.local-root
[[ "$base" =~ ^/tmp/gh200-llm\.[a-zA-Z0-9]+$ ]]
test "$(stat -c '%u:%a' "$base")" = "${UID}:700"
case "$1" in image|mistral) engine="$1"; shift;; *) exit 64;; esac
target=$base/$engine
case "${1:-}" in
  --check|--inspect|--load-cpu) device="" ;;
  --serve|"") device=0 ;;
  *) echo 'Specify --check, --inspect, --load-cpu or --serve.' >&2; exit 64 ;;
esac
cuda=/usr/local/cuda-13.1
cache="$base/cache/$engine"
mkdir -p "$cache" "$base/tmp/$engine"
exec /usr/bin/env -i HOME="$base/home" USER="$(id -un)" PATH="$target/bin:$cuda/bin:/usr/bin:/bin" \
  LANG=C.UTF-8 TMPDIR="$base/tmp/$engine" XDG_CACHE_HOME="$cache" \
  VIRTUAL_ENV="$target" CUDA_HOME="$cuda" CUDA_VISIBLE_DEVICES="$device" \
  CUDA_CACHE_PATH="$cache/cuda" TRITON_CACHE_DIR="$cache/triton" \
  TORCHINDUCTOR_CACHE_DIR="$cache/inductor" TORCH_EXTENSIONS_DIR="$cache/torch-extensions" \
  HF_HOME="$cache/hf" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
  HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_PROGRESS_BARS=1 DO_NOT_TRACK=1 \
  VLLM_NO_USAGE_STATS=1 VLLM_DO_NOT_TRACK=1 VLLM_LOGGING_LEVEL=ERROR \
  VLLM_HOST_IP=127.0.0.1 VLLM_ENABLE_V1_MULTIPROCESSING=0 VLLM_WORKER_MULTIPROC_METHOD=spawn \
  VLLM_RPC_BASE_PATH="$base/tmp/$engine" VLLM_CACHE_ROOT="$cache/vllm" \
  TOKENIZERS_PARALLELISM=false PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OPENBLAS_NUM_THREADS=1 MAX_JOBS=4 \
  "$target/bin/python" -IBu "$here/$engine.py" "$@"
