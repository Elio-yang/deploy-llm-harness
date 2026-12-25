# Reproducing the private ARM64 dependencies

This applies to the preview drivers on an ARM64 GH200 host. Treat the contents of `.local-root` as temporary, since GH-local scratch can be purged. Use a **new** private directory for a replacement and leave any working installation in place until the change is coordinated. The two lock files contain package versions. Install the optional Mistral package separately from its pinned source.

The setup used Python 3.12.16 from uv 0.14.0. The GH host has Python 3.10 and CUDA 13.1. The media and text stacks have different torchvision pins. Keep the environments separate.

From `gh200/multimodel-runtime`, run these steps in a fresh Bash subshell. For Qwen Image only, stop after installing `image.lock`. For MOSS alone, stop after writing `.local-root` and follow the native build below. They do not fetch model data. They require network access to the official software sources.

```bash
set -eu
umask 077
test ! -e .local-root
B=$(mktemp -d /tmp/gh200-llm.XXXXXXXXXX)
printf '%s\n' "$B" >.local-root
mkdir -m 700 "$B"/{tmp,home,cache,src,python}
export HOME="$B/home" XDG_CACHE_HOME="$B/cache" TMPDIR="$B/tmp"
export UV_CACHE_DIR="$B/cache/uv" UV_PYTHON_INSTALL_DIR="$B/python"
export PATH="$B/bootstrap/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 PIP_CONFIG_FILE=/dev/null
export CUDA_VISIBLE_DEVICES="" GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
unset PYTHONPATH PYTHONHOME LD_LIBRARY_PATH LD_PRELOAD GIT_ASKPASS SSH_AUTH_SOCK
unset HF_TOKEN HUGGING_FACE_HUB_TOKEN PIP_INDEX_URL PIP_EXTRA_INDEX_URL UV_INDEX_URL UV_EXTRA_INDEX_URL
/usr/bin/python3 -IB -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-deps --no-compile --target "$B/bootstrap" uv==0.14.0
uv python install 3.12.16 --no-bin
uv venv --python 3.12.16 "$B/image"
uv pip install --python "$B/image/bin/python" --only-binary=:all: -r image.lock
# Optional Mistral environment
uv venv --python 3.12.16 "$B/mistral"
grep -v '^-e ' mistral.lock >"$B/mistral-deps.txt"
uv pip install --python "$B/mistral/bin/python" --only-binary=:all: -r "$B/mistral-deps.txt"
git init -q "$B/src/mistral"
git -C "$B/src/mistral" -c credential.helper= fetch --depth=1 https://github.com/mistral/Mistral5-NemoChonk-Preview.git 16916ca8d880553d3fa46e40715654c1b6d2f2c3
git -C "$B/src/mistral" checkout --detach FETCH_HEAD
export VLLM_PRECOMPILED_WHEEL_COMMIT=5443de9e975463966b139b7d0432f074b3f0cfc2
export VLLM_PRECOMPILED_WHEEL_LOCATION="$B/src/vllm-0.35.0rc1.dev1031+g5443de9e9-cp311-abi3-manylinux_2_28_aarch64.whl"
curl -q -fsSL "https://wheels.vllm.ai/$VLLM_PRECOMPILED_WHEEL_COMMIT/vllm-0.35.0rc1.dev1031%2Bg5443de9e9-cp311-abi3-manylinux_2_28_aarch64.whl" -o "$VLLM_PRECOMPILED_WHEEL_LOCATION"
printf '580cdc7b90b56f04fa707fa7a9bd03b9415faa99655034de06d788d24af5f65a  %s\n' "$VLLM_PRECOMPILED_WHEEL_LOCATION" | sha256sum -c -
export CUDA_HOME=/usr/local/cuda-13.1 PATH="$B/mistral/bin:/usr/local/cuda-13.1/bin:$PATH"
export VLLM_TARGET_DEVICE=cuda VLLM_USE_PRECOMPILED=1 TORCH_CUDA_ARCH_LIST=9.0 MAX_JOBS=4
uv pip install --offline --no-deps --no-build-isolation --python "$B/mistral/bin/python" -e "$B/src/mistral"
```

Repointing `.local-root` changes the supervisor's digest and requires fresh coordinated verification. Leave the last verified path untouched during active jobs. Only the supervisor should generate verification stamps. `--check` on either driver checks Python imports with CUDA devices masked. The offline test command is `"$B/image/bin/python" -IB test_runtime.py -v` after the path is configured. It uses only the supervisor's input and file-check helpers.

The CUDA 13 cuSPARSELt 0.8.1 distribution has an internal SBSA wheel tag. The Linux ARM64 binary loads here and the Torch backend recognizes it, though package checkers flag that tag. Do not change the installed wheel metadata to suppress the warning.

## Native MOSS build

Use the same private root and an ARM64 host with CUDA 13.5, CMake, Ninja, g++, libseccomp development headers and the CUDA driver library. Run from `gh200/multimodel-runtime` in a fresh shell. The build verifies both source archives and the conditioner revision before compiling the extended prompt support. It refuses to overwrite an installed executable.

```bash
set -eu
umask 077
read -r B <.local-root
mkdir -m 700 "$B/moss"
curl -q -fsSL https://codeload.github.com/leejet/stable-diffusion.cpp/tar.gz/0a45f1ec4c4dde81ac8fe1b231bed42756498649 -o "$B/moss/sd.tar.gz"
curl -q -fsSL https://codeload.github.com/leejet/ggml/tar.gz/26f3353cd91d165d3668419079b8e79e33454747 -o "$B/moss/ggml.tar.gz"
./moss-build.sh --build
sha256sum "$B/moss/bin/moss-native" | cut -c1-64 >moss-native.sha256
./moss.sh --check
```

Return to the [workspace setup](../../workspace/README.md) to verify the installed worker before using it from a browser.
