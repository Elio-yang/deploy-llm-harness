#!/usr/bin/env bash
# Restore pinned release binaries without installing a system service.
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
mkdir -p "$root/runtime/terminal"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
cd "$tmp"

fetch() {
    curl --proto '=https' --proto-redir '=https' --fail --silent --show-error \
        --retry 2 --location --max-time 150 "$1" -o "$2"
    printf '%s  %s\n' "$3" "$2" | sha256sum --check --quiet -
}

restore() {
    local target=$1 cpu=$2 target_dir="$root/runtime/terminal/$1"
    mkdir "$target"
    mkdir -p "$target_dir"
    fetch "https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.$target" "$target/ttyd" "$3"
    fetch "https://github.com/caddyserver/caddy/releases/download/v2.11.9/caddy_2.11.9_linux_$cpu.tar.gz" "$target/caddy.tgz" "$4"
    tar --no-same-owner -xzf "$target/caddy.tgz" -C "$target" caddy
    install -m 700 "$target/ttyd" "$target/caddy" "$target_dir/"
}

restore x86_64 amd64 \
    8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55 \
    5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb
restore aarch64 arm64 \
    b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165 \
    5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165
