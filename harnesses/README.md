# Coding clients

Run each client from the trusted checkout it should work on. It reads and edits files on the machine running the client. The model endpoint receives the context supplied by the client.

| Client | API | Linux prerequisites |
|---|---|---|
| Codex CLI | Responses | Native `codex` on PATH or a project ARM64 install under `runtime/codex-linux-arm64/bin/` |
| OpenCode | Chat Completions | `opencode` on PATH on x86-64 or the pinned ARM64 install below |
| Claude Code | Anthropic Messages | `claude` on PATH on x86-64 or the pinned ARM64 install below |

The reference used Codex CLI 0.178.0, OpenCode 1.19.6 and Claude Code 2.1.351. Install native clients using the vendors' instructions. On Linux ARM64, `./gh200/fetch-clients.sh` verifies pinned OpenCode and Claude downloads and installs them with mode 0700. It leaves Codex separate.

## Normal use

```bash
ROOT=/path/to/deploy-llm-harness
cd /path/to/your/project
"$ROOT/qagent.sh" codex
"$ROOT/qagent.sh" opencode
"$ROOT/qagent.sh" claude
```

Choose one command at a time. The default endpoint is `127.0.0.1:8080`. For a Linux client using a local SSH forward, set `QWEN_PORT=18080` before the launcher. Settings and history live below `${XDG_STATE_HOME:-$HOME/.local/state}/qwen4-clients`, partitioned by architecture, port, research mode and client. Codex keeps its first-run template so subsequent trust choices survive. Use fresh state to test a modified template.

The launcher passes a restricted environment to each client. It does not sandbox filesystem access. Use the normal approval dialog to inspect each tool call. Client logs, history and provider traffic can persist independently of llama.cpp.

## Optional research

```bash
QWEN_RESEARCH=1 "$ROOT/qagent.sh" opencode
```

Replace `opencode` with `codex` or `claude`. The [MCP server](../research/README.md) exposes web search, paper search and DOI lookup over stdio. Approve public terms only. Codex uses an authenticated, temporary loopback [adapter](codex_research.py) to translate the research namespace to function names understood by llama.cpp b13368. The adapter forwards only Responses requests and exits with the client.

In the original deployment all three clients retrieved the Python dataclasses documentation and the 2017 paper *Attention Is All You Need*. Claude initially claimed the tools were unavailable. Checking `/mcp` and naming `mcp__research__web_search` and `mcp__research__paper_search` explicitly worked. OpenCode required interactive, one-time approvals.

## Smoke checks

- `python3 tools/check_harnesses.py` asks each installed client for a value from a disposable Git fixture.
- `python3 -B gh200/harness_smoke.py codex` checks a real edit and before/after tests against an idle GH200 trial. It also accepts `claude` and `opencode`. The latter requires a real terminal. Review the fixture patch and exact test command before allowing either. The runner stores synthetic evidence under ignored `gh200/logs/`.
- `python3 -B gh200/check_research.py public-probe` contacts two external providers using fixed public examples. Replace `public-probe` with an interactive client name to check a live GH200 trial. Confirm actual calls in the client and compare its citations with the returned records.
