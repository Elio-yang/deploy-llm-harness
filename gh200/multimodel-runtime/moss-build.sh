#!/bin/bash
# Offline recovery only. Never invoked by moss.sh. Supply the pinned source
# archives in the private moss directory before running with --build.
set -eu
umask 077
export PATH=/usr/local/cuda-13.5/bin:/usr/bin:/bin CUDA_HOME=/usr/local/cuda-13.5
export CUDA_VISIBLE_DEVICES="" GIT_CONFIG_NOSYSTEM=1
unset LD_PRELOAD LD_LIBRARY_PATH CMAKE_PREFIX_PATH
cd "$(dirname "$(realpath "$0")")"
test "$UID" -ne 0
test "$(uname -m)" = aarch64
read -r B <.local-root
[[ "$B" =~ ^/tmp/gh200-llm\.[[:alnum:]]+$ && ! -L "$B" ]]
M="$B/moss"
for dir in "$B" "$M"; do
    test "$(stat -c '%u:%a' "$dir")" = ${UID}:700
done
test ! -e "$M/bin/moss-native"
mkdir -p "$M"/{home,tmp,cache}
export HOME="$M/home" TMPDIR="$M/tmp" XDG_CACHE_HOME="$M/cache"
case "${1:-}" in
  --build)
    (
      cd "$M"
      sha256sum --check <<'PINS'
e9bf571ce73ad295ff6c696c607cd7913c4dde88b3a7fa48bdbea21760d39b42  sd.tar.gz
eace827499d188148518aa2bfffaacd2ad2dc299cec3c2c734d30052dd58616b  ggml.tar.gz
PINS
      test ! -e build135
      mkdir upstream
      tar -xzf sd.tar.gz --no-same-owner --strip-components=1 -C upstream
      tar -xzf ggml.tar.gz --no-same-owner --strip-components=1 -C upstream/ggml
      cmake -S upstream -B build135 -G Ninja \
        -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_BUILD_TYPE=Release \
        -DSD_BUILD_EXAMPLES=OFF \
        -DSD_BUILD_SHARED_LIBS=OFF \
        -DSD_BUILD_SHARED_GGML_LIB=OFF \
        -DBUILD_SHARED_LIBS=OFF \
        -DSD_CUDA=ON \
        -DCMAKE_CUDA_ARCHITECTURES=90 \
        -DCMAKE_CUDA_COMPILER="$CUDA_HOME/bin/nvcc" \
        -DCUDAToolkit_ROOT="$CUDA_HOME" \
        -DSD_CUDA_CUTLASS_PATH:PATH= \
        -DSD_WEBM=OFF \
        -DSD_WEBP=OFF \
        -DSD_OPENSSL=OFF \
        -DGGML_CUDA_NCCL=OFF \
        -DGGML_NATIVE=ON \
        -DGGML_CUDA_GRAPHS=OFF \
        -DGGML_CUDA_FA_ALL_QUANTS=OFF \
        -DGGML_CCACHE=OFF \
        -DGGML_BUILD_TESTS=OFF \
        -DGGML_BUILD_EXAMPLES=OFF
      nice -n 10 ninja -C build135 -j "${BUILD_JOBS:-8}" stable-diffusion
    ) ;;
  --link) test -s "$M/build135/libstable-diffusion.a" ;;
  *) echo 'Use --build with pinned sources or --link with completed libraries.' >&2; exit 64 ;;
esac
/usr/bin/python3 -IBS moss-context.py "$M" "$M"
g++ -I"$M/upstream/src" -std=c++17 -O2 -fstack-protector-strong -Wall -Wextra -Werror -I"$M/upstream/ggml/include" -I"$CUDA_HOME/include" -I"$M/upstream/include" -c moss-native.cpp -o "$M/native.o"
mkdir -p "$M/bin"
build="$M/build135"
g++ -o "$M/bin/moss-native" "$M/native.o" -Wl,-z,relro,-z,now \
  "$M/limits.o" -Wl,--start-group "$build/libstable-diffusion.a" "$build/ggml/src/libggml.a" \
  "$build/ggml/src/libggml-cpu.a" "$build/ggml/src/ggml-cuda/libggml-cuda.a" \
  "$build/ggml/src/libggml-base.a" -Wl,--end-group \
  -L"$CUDA_HOME/lib64" -Wl,-rpath,"$CUDA_HOME/lib64" -lcudart -lcublas -lcublasLt -lcuda \
  -fopenmp -pthread -ldl -lm -lseccomp
chmod 700 "$M/bin/moss-native"
file "$M/bin/moss-native"
sha256sum "$M/bin/moss-native"
