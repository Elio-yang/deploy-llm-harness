#!/usr/bin/env bash
# Source this after nvm in Bash. Keep the existing Codex on x86-64.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    echo "Use: source \"$0\"" >&2
    exit 2
fi

case "$(uname -s)-$(uname -m)" in
    Linux-aarch64|Linux-arm64)
        _qwen_codex_arm="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/runtime/codex-linux-arm64"
        if [[ ! -x "$_qwen_codex_arm/bin/codex" ]]; then
            echo "Missing ARM64 Codex under $_qwen_codex_arm. See harnesses/README.md." >&2
            unset _qwen_codex_arm
            return 1
        fi
        if [[ "$PATH" != "$_qwen_codex_arm/bin:$_qwen_codex_arm/codex-path:"* ]]; then
            export PATH="$_qwen_codex_arm/bin:$_qwen_codex_arm/codex-path:$PATH"
        fi
        unset _qwen_codex_arm
        hash -r
        ;;
esac
