#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")"
[[ $(uname -s) = Linux && $(uname -m) = aarch64 ]]
export PATH=/usr/local/cuda-13.5/bin:/usr/bin:/bin
export LD_LIBRARY_PATH=/usr/local/cuda-13.5/lib64
mkdir -p logs bin
d=$(mktemp -d)
trap 'rm -r -- "$d"' EXIT
exec >logs/build.log 2>&1
curl --retry 3 -fsSL https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b13368 -o "$d/src.tar.gz"
echo "81e1232e7d10e175aeb1fcde4457c8f560475883c227639f18e7a7d995039f19  $d/src.tar.gz" | sha256sum -c -
tar -xzf "$d/src.tar.gz" -C "$d"
src="$d/llama.cpp-b13368"
cmake -G Ninja -S "$src" -B "$d/build" -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=90 -DGGML_NATIVE=ON -DBUILD_SHARED_LIBS=OFF -DGGML_CCACHE=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_NUMBER=13368 -DLLAMA_BUILD_COMMIT=b13368 -DLLAMA_USE_PREBUILT_UI=ON
nice -n 10 cmake --build "$d/build" --target llama-server -j "${BUILD_JOBS:-28}"
grep -q "UI: embedded" logs/build.log
install -m 700 "$d/build/bin/llama-server" bin/llama-server.new
mv -f bin/llama-server.new bin/llama-server
install -m 640 "$src/LICENSE" bin/LICENSE
file bin/llama-server
ldd bin/llama-server
bin/llama-server --version
bin/llama-server --help > logs/help.txt
