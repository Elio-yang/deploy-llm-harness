#!/usr/bin/env bash
# Route by host architecture. Never start a server on a different machine.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
case "$(uname -m)" in
    x86_64)
        exec "$root/cpu/qwen4.sh" "$@"
        ;;
    aarch64|arm64)
        if [[ ${1-} != serve ]]; then
            echo "On GH200 use ./qwen4.sh serve for the web UI and API." >&2
            exit 2
        fi
        shift
        exec "$root/gh200/serve.sh" "$@"
        ;;
    *)
        echo "Unsupported architecture: $(uname -m)" >&2
        exit 1
        ;;
esac
