#!/usr/bin/env bash
# Rebuild the x86-64 CPU reference or an optional SM90 CUDA profile.
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")"
[[ $(uname -s) = Linux && $(uname -m) = x86_64 ]] || { echo 'Use an x86-64 Linux host' >&2; exit 1; }
case ${1:-cpu} in
    cpu) out=bin/cpu; gpu=(-DGGML_CUDA=OFF) ;;
    cuda)
        out=bin
        export PATH=/usr/local/cuda-12.8/bin:$PATH
        gpu=(-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=90)
        ;;
    *) echo 'Usage: cpu/build.sh [cpu|cuda]' >&2; exit 2 ;;
esac
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
curl --retry 3 -fsSL https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b13368 -o "$work/src.tar.gz"
echo "81e1232e7d10e175aeb1fcde4457c8f560475883c227639f18e7a7d995039f19  $work/src.tar.gz" | sha256sum -c -
tar -xzf "$work/src.tar.gz" -C "$work"
src="$work/llama.cpp-b13368"
cmake -G Ninja -S "$src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release \
    "${gpu[@]}" -DGGML_NATIVE=ON -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON -DLLAMA_CURL=OFF \
    -DLLAMA_BUILD_NUMBER=13368 -DLLAMA_BUILD_COMMIT=b13368 -DLLAMA_USE_PREBUILT_UI=ON
cmake --build "$work/build" --target llama-server llama-cli -j "${BUILD_JOBS:-8}"
for exe in llama-server llama-cli; do
    install -m 700 "$work/build/bin/$exe" "$out/$exe.new"
    mv -f "$out/$exe.new" "$out/$exe"
done
install -m 640 "$src/LICENSE" "$out/LICENSE"
"$out/llama-server" --version
