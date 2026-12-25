#!/bin/bash
# Disposable downloads for the two clients that only have x86 binaries here.
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")"
[[ $(uname -s) = Linux && $(uname -m) = aarch64 ]]
mkdir -p logs bin
d=$(mktemp -d /tmp/qwen4-clients.XXXXXXXX)
trap 'rm -rf -- "$d"' EXIT
root=$PWD
cd "$d"
fetch(){
    curl -fLsS --retry 2 "https://registry.npmjs.org/$1" -o "$2.tgz"
    test "$(openssl dgst -sha512 -binary "$2.tgz" | openssl base64 -A)" = "$3"
    tar -tzf "$2.tgz"
}
fetch opencode-linux-arm64/-/opencode-linux-arm64-1.19.6.tgz opencode WnlZe6BgxKMeauniWrfiKNSq2tkz4FGwAdsBMeN5WPwsxURVu6Qm2eQuv1SvmJYGEmNKxyVfX3m1worvcP+c9Q==
fetch @anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.351.tgz claude E0JLEgXPxeqVIukwT7PzRnecYDAErfQ+O8ScNRjJY2FfH4j6b2/b+OaT3vrPasIL6IoX4iWPb79de8OQtZMagQ==
cd "$root"
tar -xOzf "$d/opencode.tgz" package/bin/opencode > "$d/opencode"
tar -xOzf "$d/claude.tgz" package/claude > "$d/claude"
chmod 700 "$d/opencode" "$d/claude"
file "$d/opencode" "$d/claude"
mkdir -p "$d/empty"
for exe in opencode claude; do
    env -i HOME="$d/empty" PATH=/usr/bin:/bin "$d/$exe" --version
done
install -d -m 700 bin/clients
install -m 700 "$d/opencode" "$d/claude" bin/clients/
sha256sum bin/clients/claude bin/clients/opencode > logs/clients.sha256
