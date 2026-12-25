#!/usr/bin/env bash
# Rebuild the two pinned xterm.js browser bundles and notices without npm install.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
mkdir -p web
tmp=$(mktemp -d)
trap 'python3 -IS -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$tmp"' EXIT

fetch_xterm_archive() {
    local name=$1 version=$2 hash=$3 archive="$tmp/$1.tgz"
    curl --proto '=https' --fail --silent --show-error --retry 2 \
        "https://registry.npmjs.org/@xterm/$name/-/$name-$version.tgz" -o "$archive"
    printf '%s  %s\n' "$hash" "$archive" | sha256sum -c -
    # Strip only the source-map pointer. Production does not ship the maps.
    tar xOf "$archive" "package/lib/$name.js" | sed '/^\/\/# sourceMappingURL=/d' > "$tmp/$name.js"
    tar xOf "$archive" package/LICENSE > "$tmp/LICENSE-$name.txt"
}
fetch_xterm_archive xterm 6.0.0 908e66e04af6c8dc6b00dd3b54de088e2e81e5ed866284fd6c2fb3c2d1c7a3f6
fetch_xterm_archive addon-fit 0.11.0 26003b4517a132b64e4ff228fd88a5fda3fff5e606c76093f6dcff772e9ecec0
tar xOf "$tmp/xterm.tgz" package/css/xterm.css > "$tmp/xterm.css"
install -m 600 "$tmp/"*.js "$tmp/"*.css "$tmp/"*.txt ../web/assets/qwen.svg ../web/assets/LICENSE-lobe-icons.txt web/
