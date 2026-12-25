#!/usr/bin/env bash
# Start a client in the caller's working directory. The model stays in qwen4.sh.
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
client=${1:-help}
case "$client" in
    codex|claude|opencode) shift ;;
    *)
        echo 'Usage: [QWEN_RESEARCH=1] qagent.sh {codex|claude|opencode} [client arguments...]'
        case "$client" in help|-h|--help) exit 0;; *) exit 2;; esac ;;
esac

port=${QWEN_PORT:-8080}
if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
    echo 'QWEN_PORT must be a port number from 1 to 65535.' >&2
    exit 2
fi
endpoint="http://127.0.0.1:$port"
state="${XDG_STATE_HOME:-$HOME/.local/state}/qwen4-clients"
arch=$(uname -m)
opencode_bin=$(command -v opencode || true)
claude_bin=claude
if [[ $arch == aarch64 || $arch == arm64 ]]; then
    state="$state/linux-arm64"
    opencode_bin="$root/gh200/bin/clients/opencode"
    claude_bin="$root/gh200/bin/clients/claude"
    # SSH commands can skip the interactive Bash setup and inherit x86 Node.
    if [[ $client == codex && -x "$root/runtime/codex-linux-arm64/bin/codex" ]]; then
        source "$root/codex-env.sh"
    fi
fi
# A forwarded server gets a separate client history and Codex trust database.
if [[ $port != 8080 ]]; then
    state="$state/port-$port"
fi
research=${QWEN_RESEARCH:-0}
case "$research" in
    0) ;;
    1)
        server="$root/research/server.py"
        if [[ ! -r "$server" ]]; then
            echo "Missing research MCP server: $server" >&2
            exit 1
        fi
        # JSON strings and TOML basic strings both accept this path literal.
        server_json=$(/usr/bin/python3 -IS -c 'import json,sys; print(json.dumps(sys.argv[1], ensure_ascii=False))' "$server")
        state="$state/research"
        ;;
    *)
        echo 'QWEN_RESEARCH must be 0 or 1.' >&2
        exit 2
        ;;
esac
state="$state/$client"
mkdir -p -- "$state"
chmod 700 "$state"

# Pass a short list of environment variables to avoid reusing cloud credentials
# or the active settings of a different agent. This is not a filesystem sandbox.
local_env=(
    env -i "HOME=$HOME" "USER=$(id -un)" "PATH=$PATH" "SHELL=${SHELL:-/bin/bash}"
    "TERM=${TERM:-xterm-256color}" "LANG=${LANG:-C.UTF-8}" "COLORTERM=${COLORTERM:-}"
    NO_PROXY=localhost,127.0.0.1
)
case "$client" in
    codex)
        # Codex also stores project trust decisions in this file. Keep those on restart.
        if [[ ! -e "$state/config.toml" ]]; then
            tmp=$(mktemp "$state/config.XXXXXXXX")
            sed "s|http://127[.]0[.]0[.]1:8080/|$endpoint/|g" "$root/harnesses/codex.toml" > "$tmp"
            if [[ $research == 1 ]]; then
                cat >> "$tmp" <<EOF

[mcp_servers.research]
command = "/usr/bin/python3"
args = ["-IS", $server_json]
enabled_tools = ["web_search", "paper_search", "lookup_doi"]
default_tools_approval_mode = "prompt"
tool_timeout_sec = 60
EOF
            fi
            mv -n "$tmp" "$state/config.toml"
            if [[ -e "$tmp" ]]; then rm -- "$tmp"; fi
        fi
        if [[ $research == 1 ]]; then
            exec "${local_env[@]}" "CODEX_HOME=$state" /usr/bin/python3 -IS \
                "$root/harnesses/codex_research.py" "$port" "$@"
        fi
        exec "${local_env[@]}" "CODEX_HOME=$state" codex "$@"
        ;;
    claude)
        mcp=()
        if [[ $research == 1 ]]; then
            mcp=(--mcp-config '{"mcpServers":{"research":{"type":"stdio","command":"/usr/bin/python3","args":["-IS",'"$server_json"']}}}')
            local_env+=(ENABLE_TOOL_SEARCH=false)
        fi
        # Claude Code appends /v1/messages. The local server needs no credential.
        exec "${local_env[@]}" "CLAUDE_CONFIG_DIR=$state" \
            "ANTHROPIC_BASE_URL=$endpoint" ANTHROPIC_API_KEY=local-only \
            ANTHROPIC_DEFAULT_HAIKU_MODEL=qwen4-v3-q8 \
            ANTHROPIC_DEFAULT_SONNET_MODEL=qwen4-v3-q8 \
            ANTHROPIC_DEFAULT_OPUS_MODEL=qwen4-v3-q8 \
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 \
            "$claude_bin" --bare --effort xhigh --strict-mcp-config "${mcp[@]}" --setting-sources "" \
            --permission-mode manual --tools Read,Glob,Grep,Edit,Write,Bash \
            --model qwen4-v3-q8 "$@"
        ;;
    opencode)
        if [[ $research == 1 ]]; then
            local_env+=('OPENCODE_CONFIG_CONTENT={"mcp":{"research":{"type":"local","command":["/usr/bin/python3","-IS",'"$server_json"'],"enabled":true,"timeout":60000}},"permission":{"research_*":"ask"}}')
        fi
        if [[ ! -x "$opencode_bin" ]]; then
            echo "Missing OpenCode executable. See $root/harnesses/README.md." >&2
            exit 1
        fi
        config="$root/harnesses/opencode.json"
        if [[ $port != 8080 ]]; then
            tmp=$(mktemp "$state/endpoint.XXXXXXXX")
            sed "s|http://127[.]0[.]0[.]1:8080/|$endpoint/|g" "$config" > "$tmp"
            config="$state/endpoint.json"
            mv "$tmp" "$config"
        fi
        exec "${local_env[@]}" "XDG_CONFIG_HOME=$state/config" "XDG_DATA_HOME=$state/data" \
            "XDG_CACHE_HOME=$state/cache" "XDG_STATE_HOME=$state/state" \
            "OPENCODE_CONFIG=$config" OPENCODE_DISABLE_PROJECT_CONFIG=true \
            OPENCODE_DISABLE_MODELS_FETCH=true OPENCODE_DISABLE_AUTOUPDATE=true \
            OPENCODE_DISABLE_CLAUDE_CODE=true OPENCODE_DISABLE_EXTERNAL_SKILLS=true \
            OPENCODE_DISABLE_DEFAULT_PLUGINS=true OPENCODE_DISABLE_LSP_DOWNLOAD=true \
            "$opencode_bin" --pure "$@"
        ;;
esac
