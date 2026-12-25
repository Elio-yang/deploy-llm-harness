#!/bin/bash
set -eu
umask 077
ulimit -c 0
export PATH=/usr/bin:/bin
here=$(cd -P -- "$(/usr/bin/dirname -- "$0")" && pwd)
cd "$here"
[[ $(stat -c '%u:%a' .) = ${UID}:700 && $UID -ne 0 ]]
case "$#:${1-}" in
    0:) device=""; if [[ ${CUDA_VISIBLE_DEVICES-0} = 0 ]]; then device=0; fi ;;
    1:--check|1:--inspect) device="" ;;
    *) exit 64 ;;
esac
read -r base <.local-root
[[ "$base" =~ ^/tmp/gh200-llm\.[[:alnum:]]+$ ]]
for path in "$base" "$base/moss" "$base/moss/home" "$base/moss/tmp"; do
    test "$(stat -c '%u:%a' "$path")" = ${UID}:700
done
exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 USER="$(id -un)" HOME="$base/moss/home" \
    TMPDIR="$base/moss/tmp" CUDA_VISIBLE_DEVICES="$device" CUDA_CACHE_DISABLE=1 \
    OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=1 GGML_BACKTRACE_DISABLE=1 \
    /usr/bin/python3 -IBSu "$here/moss.py" "$@"
